"""The run-through: what the wind and swell have actually been doing, in plain sentences.

Everything here works on hours, {hour: {'wind_speed', 'wind_direction', 'height', 'period'}},
where 'period' is only filled when the buoy could feel real swell under the chop. No network
and no database, so any saved day can be replayed through it (see tests/test_story.py).
"""
import math
from datetime import timedelta
from statistics import mean, median

import config
import rules
import words

LIGHT = config.LIGHT_WIND_KN
WAKING = range(5, 21)          # the hours a day's summary covers


def _hour(t):
    return {0: 'midnight', 12: 'noon'}.get(t.hour, words.hour(t))


def _direction(rows):
    u = sum(r['wind_speed'] * math.sin(math.radians(r['wind_direction'])) for r in rows)
    v = sum(r['wind_speed'] * math.cos(math.radians(r['wind_direction'])) for r in rows)
    return math.degrees(math.atan2(u, v)) % 360


def _state(speed, deg, before=None):
    """'light', 'offshore', 'strong' (offshore but too much) or 'messy'. A knot of give around
    the light-wind line stops an 8 knot day from reading as a dozen changes."""
    limit = LIGHT + (1 if before == 'light' else 0)
    if speed <= limit:
        return 'light'
    if rules.in_range(deg, *config.OFFSHORE_WIND):
        return 'offshore' if speed <= config.MAX_OFFSHORE_KN else 'strong'
    return 'messy'


def spells(hours):
    """Boil hours down to at most three spells: [{'state', 'start', 'end', 'rows'}]."""
    known = [(t, r) for t, r in sorted(hours.items())
             if r.get('wind_speed') is not None and r.get('wind_direction') is not None]
    out = []
    for t, r in known:
        state = _state(r['wind_speed'], r['wind_direction'], out[-1]['state'] if out else None)
        if out and out[-1]['state'] == state:
            out[-1]['rows'].append(r)
            out[-1]['end'] = t + timedelta(hours=1)
        else:
            out.append({'state': state, 'start': t, 'end': t + timedelta(hours=1), 'rows': [r]})
    # Fold short blips into the longer spell beside them until it reads as a sentence.
    while len(out) > 1:
        i = min(range(len(out)), key=lambda n: len(out[n]['rows']))
        if len(out) <= 3 and len(out[i]['rows']) >= 2:
            break
        beside = [n for n in (i - 1, i + 1) if 0 <= n < len(out)]
        keep = max(beside, key=lambda n: len(out[n]['rows']))
        a, b = sorted((i, keep))
        out[a:b + 1] = [{'state': out[keep]['state'], 'start': out[a]['start'], 'end': out[b]['end'],
                         'rows': out[a]['rows'] + out[b]['rows']}]
        n = 1
        while n < len(out):          # neighbours can now match
            if out[n]['state'] == out[n - 1]['state']:
                out[n - 1].update(end=out[n]['end'], rows=out[n - 1]['rows'] + out[n]['rows'])
                del out[n]
            else:
                n += 1
    return out


def _spell_words(s):
    top = max(r['wind_speed'] for r in s['rows'])
    if s['state'] == 'light':
        return 'light'
    if s['state'] == 'offshore':
        return f'offshore up to {top:.0f} knots'
    if s['state'] == 'strong':
        return f'strong offshore up to {top:.0f} knots'
    deg = _direction(s['rows'])
    if rules.in_range(deg, 22.5, 157.5):
        return f"{'a sea breeze' if top < 15 else 'onshore wind'} up to {top:.0f} knots"
    return f'{rules.direction_word(deg)}erly wind up to {top:.0f} knots'


def wind_line(hours, whole='all day'):
    """'Light until noon, then a sea breeze up to 10 knots until 7pm, then light.'"""
    parts = spells(hours)
    if not parts:
        return ''
    if len(parts) == 1:
        state = parts[0]['state']
        mixed = any(_state(r['wind_speed'], r['wind_direction'], state) != state for r in parts[0]['rows'])
        text = f"{'mostly ' if mixed else ''}{_spell_words(parts[0])} {whole}"
    else:
        text = ', then '.join(_spell_words(p) + (f" until {_hour(p['end'])}" if p is not parts[-1] else '')
                              for p in parts)
    return text[0].upper() + text[1:] + '.'


def _swell(hours):
    """(average height, typical seconds apart or None when it's mostly chop)"""
    heights = [r['height'] for r in hours.values() if r.get('height') is not None]
    periods = [r['period'] for r in hours.values() if r.get('height') is not None and r.get('period')]
    if not heights:
        return None, None
    return mean(heights), median(periods) if len(periods) * 2 >= len(heights) else None


def swell_line(hours):
    height, period = _swell(hours)
    if height is None:
        return ''
    return (f'Swell around {height:.1f} m, {period:.0f} seconds apart.' if period
            else f'Mostly chop, around {height:.1f} m.')


def swell_trend(hours, now):
    """The last three hours against the same hours yesterday."""
    last = {t: r for t, r in hours.items() if now - timedelta(hours=4) < t <= now}
    before = {t: r for t, r in hours.items() if now - timedelta(hours=28) < t <= now - timedelta(hours=24)}
    (h, p), (h0, p0) = _swell(last), _swell(before)
    if h is None:
        return ''
    gap = f', {p:.0f} seconds apart' if p else ''
    if h0 is None:
        return swell_line(last)
    if p and not p0:
        return f'Real swell now{gap}. This time yesterday was just chop.'
    if h - h0 >= 0.1 and h >= h0 * 1.2:
        return (f'Swell is up from {h0:.1f} to {h:.1f} m since this time yesterday{gap}.' if p else
                f'Choppier than this time yesterday, up from {h0:.1f} to {h:.1f} m, but no real swell in it.')
    if h0 - h >= 0.1 and h0 >= h * 1.2:
        return f"{'Swell' if p else 'Chop'} is down from {h0:.1f} to {h:.1f} m since this time yesterday{gap}."
    if p and p - p0 >= 3:
        return f'Same size as this time yesterday, {h:.1f} m, but more push: {p:.0f} seconds apart, was {p0:.0f}.'
    return f"{'Swell' if p else 'Chop'} steady at {h:.1f} m{gap}."


def change(hours, expected, now, wind):
    """The thing worth noticing right now, or None: {'title', 'detail', 'cleaner'}. 'cleaner' means
    a messy wind has just died or swung offshore, which is worth a phone alert if there's swell.

    hours: measured. expected: {hour: knots} from the forecast made the day before.
    wind: the last 20 minutes at the port, {'wind_speed', 'wind_direction'}."""
    speed, deg = wind.get('wind_speed'), wind.get('wind_direction')
    if speed is None:
        return None
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    past = [(this_hour - timedelta(hours=n), hours.get(this_hour - timedelta(hours=n), {})) for n in range(1, 6)]
    past = [(t, r) for t, r in past if r.get('wind_speed') is not None and r.get('wind_direction') is not None]
    messy = [(t, r) for t, r in past if _state(r['wind_speed'], r['wind_direction']) == 'messy']
    fc, last_fc = expected.get(this_hour), expected.get(this_hour - timedelta(hours=1))
    last = past[0] if past and past[0][0] == this_hour - timedelta(hours=1) else None
    # Two hours running, so one odd reading doesn't count. The port normally reads a couple of
    # knots over the forecast, so "calmer" needs a smaller gap than "windier".
    calmer = (speed <= LIGHT < (fc or 0) and fc - speed >= 3 and last and last[1]['wind_speed'] <= LIGHT
              and (last_fc or 0) - last[1]['wind_speed'] >= 3)
    windier = (fc is not None and last_fc is not None and speed > LIGHT and speed - fc >= 8 and last
               and last[1]['wind_speed'] - last_fc >= 8)
    said = f' The forecast had {fc:.0f}.' if fc is not None and (calmer or windier) else ''

    if messy:
        top_t, top = max(messy, key=lambda m: m[1]['wind_speed'])
        was = f"{top['wind_speed']:.0f} knots at {_hour(top_t)}, {speed:.0f} now.{said}"
        if speed <= LIGHT and top['wind_speed'] - speed >= 4:
            return {'title': 'The wind has dropped off', 'detail': was, 'cleaner': True}
        if len(messy) >= 2 and _state(speed, deg) == 'offshore':
            was = (f"{speed:.0f} knots off the land now. It was {top['wind_speed']:.0f} from the "
                   f"{rules.direction_word(top['wind_direction'])} at {_hour(top_t)}.{said}")
            return {'title': 'The wind has gone offshore', 'detail': was, 'cleaner': True}
    if calmer:
        return {'title': 'Calmer than forecast', 'detail': f'{speed:.0f} knots at the port.{said}', 'cleaner': False}
    if windier:
        return {'title': 'Windier than forecast', 'detail': f'{speed:.0f} knots at the port.{said}', 'cleaner': False}
    lately = [r for _, r in past[:3]]
    if (speed >= LIGHT + 4 and _state(speed, deg) == 'messy' and len(lately) == 3
            and sum(_state(r['wind_speed'], r['wind_direction']) == 'light' for r in lately) >= 2):
        return {'title': 'The wind has come up', 'detail': f'{speed:.0f} knots now, after a light spell.', 'cleaner': False}
    return None


def now_title(wind, height, real_swell):
    """'Light wind, small swell'"""
    speed, deg = wind.get('wind_speed'), wind.get('wind_direction')
    if speed is None and height is None:
        return 'No live readings right now'
    if speed is None:
        air = 'No wind reading'
    else:
        gentle = speed <= config.BREEZE_KN
        from_sea = rules.in_range(deg, 22.5, 157.5)
        side = f"{rules.direction_word(deg) or 'side'}erly"
        air = {'light': 'Light wind', 'offshore': 'Wind off the land', 'strong': 'Strong wind off the land',
               'messy': ('Light sea breeze' if gentle else 'Onshore wind') if from_sea
               else f'Light {side}' if gentle else f'{side.capitalize()} wind'}[_state(speed, deg)]
    if height is None:
        return f'{air}, no buoy reading'
    if not real_swell:
        return f'{air}, just chop'
    size = words.size(height).lower()
    return f'{air}, {size}' if size == 'nearly flat' else f'{air}, {size} swell'


def days(hours, ahead, now):
    """One paragraph each for yesterday, today and tomorrow."""
    today = now.date()

    def of(source, date, waking=WAKING):
        return {t: r for t, r in source.items() if t.date() == date and t.hour in waking}

    yesterday = of(hours, today - timedelta(days=1))
    early = now.hour < 8           # before 8 there's not enough day yet, so tell the night instead
    so_far = {t: r for t, r in of(hours, today, range(0 if early else 5, 24)).items() if t <= now}
    tomorrow = of(ahead, today + timedelta(days=1))
    later = {t: r for t, r in of(ahead, today).items() if t > now}
    lines = {
        'yesterday': [wind_line(yesterday), swell_line(yesterday)],
        'today': [wind_line(so_far, 'overnight' if early else 'all day' if now.hour >= 17 else 'so far'),
                  swell_trend(hours, now)],
        'tomorrow': [wind_line(tomorrow), swell_line(tomorrow)],
    }
    if len(later) >= 3:
        lines['today'].append(f'Forecast from here: {_lower(wind_line(later, "for the rest of the day"))}')
    return {k: ' '.join(x for x in v if x) for k, v in lines.items()}


def _lower(s):
    return s[:1].lower() + s[1:]
