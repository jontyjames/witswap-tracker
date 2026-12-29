"""Spot rules: could it be on?

Each spot gets a status (words.py turns these into what people read):
  'cooking' - every condition is met            -> "Potential"
  'maybe'   - one condition is off, or the swell is just under -> "Maybe"
  'no'      - otherwise                         -> "Not likely"
"""
import math
from datetime import timedelta

import config
import sun
import tides

DIRECTIONS = ['north', 'northeast', 'east', 'southeast', 'south', 'southwest', 'west', 'northwest']


def rounded(v, decimals=0):
    """A number as text, rounded the way people do it and the page's own code does: 12.5 is 13.
    Python would say 12, and then the sentence and the chart beside it disagree."""
    k = 10 ** decimals
    return f'{math.floor(v * k + 0.5) / k:.{decimals}f}'


def direction_word(deg):
    """'north', 'northeast' ... for people who don't read compass letters."""
    return DIRECTIONS[int(rounded(deg / 45)) % 8] if deg is not None else None


def wind_text(speed, deg):
    """Where the wind comes from, the exact angle, and how strong: 'east 104°, 6 knots'"""
    if speed is None:
        return 'no wind reading'
    if speed < 0.5:
        return 'no wind'
    where = f'{direction_word(deg)} {int(rounded(deg)) % 360}°' if deg is not None else 'any direction'
    return f"{where}, {rounded(speed)} knot{'' if rounded(speed) == '1' else 's'}"


def wind_mean(rows):
    """Several wind readings as one: the average speed, the way the air went overall (stronger readings
    count for more), and how steady that was, from 1 (it never moved) down to 0 (all over the place)."""
    speeds = [r['wind_speed'] for r in rows if r.get('wind_speed') is not None]
    known = [(r['wind_speed'], math.radians(r['wind_direction'])) for r in rows
             if r.get('wind_speed') is not None and r.get('wind_direction') is not None]
    total = sum(s for s, _ in known)
    out = {'wind_speed': round(sum(speeds) / len(speeds), 2) if speeds else None, 'wind_direction': None, 'steady': 0}
    if total:
        u, v = sum(s * math.sin(d) for s, d in known), sum(s * math.cos(d) for s, d in known)
        out.update(wind_direction=round(math.degrees(math.atan2(u, v)) % 360, 1), steady=round(math.hypot(u, v) / total, 2))
    return out


def in_range(deg, lo, hi):
    if deg is None:
        return False
    deg %= 360
    return lo <= deg <= hi if lo <= hi else (deg >= lo or deg <= hi)


def wind_ok(speed, direction):
    """(is it light, or blowing off the land and not too strong, in words)"""
    offshore = in_range(direction, *config.OFFSHORE_WIND)
    ok = speed is not None and (speed <= config.LIGHT_WIND_KN or offshore and speed <= config.MAX_OFFSHORE_KN)
    return ok, wind_text(speed, direction)


def evaluate(spot, c, when):
    """c: height, period, direction, wind_speed, wind_direction. when: aware datetime.
    Each check: name, ok, detail (numbers), need (plain English), short (why not, if special)."""
    checks, near_miss = [], False
    on_beach = 'min_surf' in spot     # judged by the size it stands up to, not the size out at the buoy
    h, p = c.get('surf' if on_beach else 'height'), c.get('period')
    least = spot['min_surf' if on_beach else 'min_height']

    ok = h is not None and h >= least
    near_miss |= (not ok and h is not None and h >= least * 0.85)
    checks.append({'name': 'Swell', 'ok': ok,
                   'need': f'Waves that stand up to {least:g} m or more' if on_beach else f'Swell of {least:g} m or more',
                   'detail': 'no data' if h is None else f'just under {least:g} m'
                   if not ok and float(rounded(h, 1)) >= least else f"{'about ' if on_beach else ''}{rounded(h, 1)} m"})

    ok = p is not None and p >= spot['min_period']
    near_miss |= (not ok and p is not None and p >= spot['min_period'] - 1)
    checks.append({'name': 'Period', 'ok': ok,
                   'need': f"Waves {spot['min_period']:g} seconds apart or more",
                   'detail': 'just chop' if p is None else f"just under {spot['min_period']:g} seconds"
                   if not ok and int(rounded(p)) >= spot['min_period'] else f'{rounded(p)} seconds'})

    if spot.get('swell_dir'):
        lo, hi = spot['swell_dir']
        d = c.get('direction')
        checks.append({'name': 'Direction', 'ok': in_range(d, lo, hi),
                       'need': f'Swell from the {direction_word((lo + hi) / 2)}',
                       'detail': f'from the {direction_word(d)}' if d is not None else 'no swell'})

    if spot.get('wind'):
        ok, detail = wind_ok(c.get('wind_speed'), c.get('wind_direction'))
        checks.append({'name': 'Wind', 'ok': ok, 'detail': detail,
                       'need': f'Wind {config.LIGHT_WIND_KN} knots or less, or up to {config.MAX_OFFSHORE_KN} from southwest round to northwest',
                       'short': 'Too windy' if in_range(c.get('wind_direction'), *config.OFFSHORE_WIND) else 'Onshore'})

    tide_rule = spot.get('tide')
    if tide_rule:
        st = tides.state_at(when)
        if tide_rule == 'rising':
            ok = bool(st and st['rising'])
            checks.append({'name': 'Tide', 'ok': ok, 'need': 'Tide coming in',
                           'detail': 'coming in' if ok else 'going out'})
        elif isinstance(tide_rule, tuple) and tide_rule[0] == 'high':
            hrs = st and st['hours_from_high']
            ok = hrs is not None and abs(hrs) <= tide_rule[1]
            detail = (f'{rounded(abs(hrs), 1)} hours {"after" if hrs > 0 else "before"} high'
                      if hrs is not None else 'unknown')
            checks.append({'name': 'Tide', 'ok': ok, 'detail': detail,
                           'need': f'Within {tide_rule[1]:g} hours of high tide'})

    fails = [x for x in checks if not x['ok']]
    swell_fail = [x for x in fails if x['name'] in ('Swell', 'Period')]
    if not fails:
        status = 'cooking'
    elif len(fails) == 1 and (not swell_fail or near_miss):
        status = 'maybe'
    else:
        status = 'no'
    return {'status': status, 'checks': checks}


def surf_height(trains):
    """Roughly how tall waves stand up as they break, in metres, from the (height, seconds apart) of each
    swell out at sea. The longer the gap, the more water each wave carries, so 0.4 m at 14 seconds makes
    a bigger wave on the beach than 0.4 m at 8. From Komar and Gaughan (1972), adding up the swells' power."""
    power = sum(h * h * p for h, p in trains if h and p)
    return round(0.39 * 9.81 ** 0.2 * power ** 0.4, 2)


def exposure(spot, direction):
    """How much of a swell's height reaches the beach, 0 to 1. The energy landing on a beach falls
    with the cosine of the angle it arrives at, and height goes with the square root of energy."""
    if not spot or spot.get('faces') is None or direction is None:
        return 1.0
    return math.sqrt(max(math.cos(math.radians(direction - spot['faces'])), 0))


def forecast_swell(r, spot=None):
    """The swell in a forecast row, ignoring wind chop and anything outside the Hawke's Bay window.

    Open-Meteo splits the sea into a primary swell, a secondary swell and wind waves.
    Returns {'height', 'period', 'direction', 'surf'}: the combined height of the swell trains
    inside the window, with period (as an estimated peak) and direction from the strongest,
    and the size they stand up to on the beach. With a spot, each train is first cut down to
    what reaches that beach.
    """
    trains = [(r.get(f'{k}_height'), r.get(f'{k}_period'), r.get(f'{k}_direction'))
              for k in ('swell', 'secondary_swell')]
    trains = [(t[0] * exposure(spot, t[2]), *t[1:]) for t in trains
              if t[0] and in_range(t[2], *config.SWELL_WINDOW)]
    trains = [t for t in trains if t[0] > 0]
    if not trains:
        return {'height': 0.0, 'period': None, 'direction': None, 'surf': 0.0}
    big = max(trains, key=lambda t: t[0] ** 2 * (t[1] or 0))   # the one carrying the most power
    return {'height': round(sum(t[0] ** 2 for t in trains) ** 0.5, 2),
            'period': round(big[1] * config.FORECAST_PERIOD_FACTOR, 1) if big[1] else None,
            'direction': big[2],
            'surf': surf_height([(t[0], (t[1] or 0) * config.FORECAST_PERIOD_FACTOR) for t in trains])}


def ground_swell_period(r):
    """What the buoy would call the peak period if there's any real swell in a forecast hour, else
    None. The buoy picks out even a small long-period swell from under bigger chop."""
    periods = [r[f'{k}_period'] * config.FORECAST_PERIOD_FACTOR for k in ('swell', 'secondary_swell')
               if (r.get(f'{k}_height') or 0) >= 0.15 and r.get(f'{k}_period')
               and in_range(r.get(f'{k}_direction'), *config.SWELL_WINDOW)]
    return max((round(p, 1) for p in periods if p >= config.SWELL_MIN_PERIOD), default=None)


def is_real_swell(sw):
    """Does this forecast swell count as real, surfable swell?"""
    return bool(sw and sw['height'] >= config.REAL_SWELL_MIN_HEIGHT
                and (sw['period'] or 0) >= config.REAL_SWELL_MIN_PERIOD)


def forecast_conditions(r, spot=None):
    """Forecast row -> the same shape the rules use for live buoy data."""
    return {**forecast_swell(r, spot),
            'wind_speed': r.get('wind_speed'), 'wind_direction': r.get('wind_direction')}


def is_daylight(t):
    rise, down = sun.times(t.date())
    return (rise - timedelta(minutes=config.FIRST_LIGHT_MIN) <= t
            <= down + timedelta(minutes=config.LAST_LIGHT_MIN))


def is_light_hour(t):
    """Is at least the middle of the hour starting at t light enough to surf?"""
    return is_daylight(t + timedelta(minutes=30))


def windows(hours):
    """Group a run of graded hours into windows of the same status ('cooking' or 'maybe').

    hours: [{'t', 'status', 'cond', 'checks'}] in time order. Each window keeps the
    conditions from its middle hour, which describes it better than its first."""
    out, run = [], []

    def close():
        if run:
            out.append({'start': run[0]['t'], 'end': run[-1]['t'] + timedelta(hours=1),
                        'status': run[0]['status'], 'cond': run[len(run) // 2]['cond'],
                        'checks': run[len(run) // 2]['checks']})
            run.clear()

    for h in hours:
        if run and (h['status'] != run[0]['status'] or h['t'] != run[-1]['t'] + timedelta(hours=1)):
            close()
        if h['status'] in ('cooking', 'maybe'):
            run.append(h)
    close()
    return out


def best_window(hours):
    """The best window in a run of hours: potential beats maybe, then the longest wins."""
    return max(windows(hours), default=None,
               key=lambda w: (w['status'] == 'cooking', w['end'] - w['start']))
