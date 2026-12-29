"""What the wind and swell have been doing, in short plain sentences.

Everything here works on hours, {hour: {'wind_speed', 'wind_direction', 'steady', 'height', 'period'}},
where 'period' is only filled when the buoy could feel real swell under the chop, and 'steady' runs from
1 (the wind never moved that hour) down to 0 (all over the place). No network and no database, so any
saved day can be replayed through it (see tests/test_story.py).
"""
import math
from datetime import timedelta
from statistics import mean, median

import config
import rules
import words
from rules import rounded

LIGHT = config.LIGHT_WIND_KN
HOUR = timedelta(hours=1)
SHIFTY_KN, SHIFTY = 2, 0.6     # weaker or less steady than this, and the wind has no real direction
CHANGE, CALM = 0.2, 0.2        # how big a change of wind has to be, and how long a calm, to be worth a mention
GROUNDSWELL = 11.5             # seconds apart, from here up it's come a long way


def _hour(t):
    return {0: 'midnight', 12: 'noon'}.get(t.hour, words.hour(t))


def turn(a, b):
    """Degrees between two directions, the short way round."""
    return abs((a - b + 180) % 360 - 180)


def _shifty(r):
    return r['wind_speed'] < SHIFTY_KN or r['wind_direction'] is None or r.get('steady', 1) < SHIFTY


def _spell(rows, shifty):
    """Some hours in a row as one spell: {'from', 'to', 'word' (None when it had no real direction), 'deg', 'rows'}"""
    deg = None if shifty else rules.wind_mean([r for _, r in rows])['wind_direction']
    return {'from': rows[0][0], 'to': rows[-1][0] + HOUR, 'word': rules.direction_word(deg), 'deg': deg, 'rows': rows}


def _spells(hours):
    """The wind cut into spells, oldest first.

    A spell costs whatever part of its wind cancels itself out (nothing when it all blows one way), plus
    a flat CHANGE for being one more spell, and the cheapest set of cuts wins. So a real change of wind
    starts a new spell, and an odd hour, or a wind sitting on the line between two names, doesn't."""
    rows = [(t, r) for t, r in sorted(hours.items()) if r.get('wind_speed') is not None]
    sums = [(0, 0, 0, 0)]                          # running totals, so any stretch adds up in one step
    for _, r in rows:
        shifty, angle = _shifty(r), math.radians(r['wind_direction'] or 0)
        weight = 0 if shifty else min(r['wind_speed'], LIGHT) / LIGHT      # a light air has less say
        sums.append(tuple(a + b for a, b in zip(sums[-1], (
            weight, weight * math.sin(angle), weight * math.cos(angle), shifty))))
    best = [(0, 0, False)]                         # up to each row: (cost, where its last spell began, shifty?)
    for end in range(1, len(rows) + 1):
        options = []
        for start in range(end - 1, -1, -1):
            if rows[end - 1][0] - rows[start][0] != (end - 1 - start) * HOUR:
                break                              # a gap in the readings is always a cut
            weight, east, north, shifty = (b - a for a, b in zip(sums[start], sums[end]))
            so_far = best[start][0] + CHANGE
            options += [(so_far + weight - math.hypot(east, north) + shifty * CALM, start, False),
                        (so_far + weight, start, True)]
        best.append(min(options))
    out, end = [], len(rows)
    while end:                                     # follow the cheapest cuts back from now
        _, start, shifty = best[end]
        spell, end = _spell(rows[start:end], shifty), start
        if out and spell['to'] == out[0]['from'] and spell['word'] == out[0]['word']:
            out[0] = _spell(spell['rows'] + out[0]['rows'], shifty)       # the same name twice is one spell
        else:
            out.insert(0, spell)
    return out


def shifts(hours):
    """The wind boiled down to its spells, to write under its arrows: [{'from', 'to', 'word', 'deg'}]"""
    return [{k: s[k] for k in ('from', 'to', 'word', 'deg')} for s in _spells(hours)]


def wind_story(hours, now):
    """Which way the wind has been, up to now: 'West overnight up to 8 knots, swung through north at 7am,
    east since 9am.' Uses the same spells as the words under the arrows, so the two always agree."""
    since, spells = now - timedelta(hours=20), []
    for s in _spells({t: r for t, r in hours.items() if t <= now}):
        rows = [(t, r) for t, r in s['rows'] if t >= since]
        if rows:
            spells.append({**s, 'rows': rows})
    if not spells:
        return ''
    if now - spells[-1]['to'] >= 2 * HOUR:
        return f"No wind readings since {_hour(spells[-1]['to'])}."

    def name(s):
        return s['word'] or ('light and shifty' if max(r['wind_speed'] for _, r in s['rows']) <= LIGHT else 'all over the place')

    def top(s):
        knots = max(r['wind_speed'] for _, r in s['rows'])
        return f' up to {rounded(knots)} knots' if len(s['rows']) >= 3 and knots >= 3 else ''

    def join(some):
        return {**some[-1], 'from': some[0]['from'], 'rows': [row for s in some for row in s['rows']]}

    latest, old = spells[-1], None
    for i in range(len(spells) - 2, -1, -1):       # the last wind before this one that held for 3 hours
        if len(spells[i]['rows']) >= 3:
            if spells[i]['word'] != latest['word']:
                old = spells[i]
                break
            latest = join(spells[i:])              # the same wind, after a wobble
    text = []
    if old:
        between = [s for s in spells if old['to'] <= s['from'] < latest['from']]
        night = (now - old['from'] < timedelta(hours=24) and old['from'].hour in (18, 19, 20, 21, 22, 23, 0)
                 and old['to'].hour in range(5, 11) and now.hour < 20)
        text.append(f"{name(old)} {'overnight' if night else 'until ' + _hour(old['to'])}{top(old)}")
        turned = [s for s in between if s['word']]
        if between and (not turned or sum(len(s['rows']) for s in between) > 4):
            text.append(f'then {name({**join(between), "word": None})}')
        elif turned:
            far = max(turned, key=lambda s: min(turn(s['deg'], x['deg']) if x['deg'] is not None else 180 for x in (old, latest)))
            text.append(f"swung through {far['word']} at {_hour(far['from'])}")
    text.append(f"{name(latest)} {'since ' + _hour(latest['from']) if latest['from'] > since else 'all day and night'}{top(latest)}")
    return words.sentence(', '.join(text))


def _swell(hours):
    """(average height, typical seconds apart or None when it's mostly chop)"""
    heights = [r['height'] for r in hours.values() if r.get('height') is not None]
    periods = [r['period'] for r in hours.values() if r.get('height') is not None and r.get('period')]
    if not heights:
        return None, None
    return mean(heights), median(periods) if len(periods) * 2 >= len(heights) else None


def _lately(hours, now):
    return {t: r for t, r in hours.items() if now - timedelta(hours=4) < t <= now}


def swell_gap(hours, now):
    """Seconds between waves lately, or None when it's mostly chop."""
    return _swell(_lately(hours, now))[1]


def swell_trend(hours, now, latest=None):
    """The last few hours at the buoy against the same hours yesterday. latest: the newest height, to
    quote as the size now, so the sentence matches the number at the top of the page."""
    (h, p), (h0, p0) = _swell(_lately(hours, now)), _swell(_lately(hours, now - timedelta(hours=24)))
    if h is None:
        return ''
    up, down = h0 is not None and h - h0 >= 0.1 and h >= h0 * 1.2, h0 is not None and h0 - h >= 0.1 and h0 >= h * 1.2
    h = latest or h
    name = 'Chop' if not p else 'Groundswell' if p >= GROUNDSWELL else 'Swell'
    gap, size, was = f', {rounded(p)} seconds apart' if p else '', rounded(h, 1), h0 is not None and rounded(h0, 1)
    if h0 is None:
        return f'{name} around {size} m{gap}.'
    if p and not p0:
        return f'Real swell now, {size} m{gap}. This time yesterday was just chop.'
    if up:
        return (f'{name} up from {was} to {size} m since this time yesterday{gap}.' if p else
                f'Choppier than this time yesterday, up from {was} to {size} m, but no real swell in it.')
    if down:
        return f'{name} down from {was} to {size} m since this time yesterday{gap}.'
    if p and p - p0 >= 3:
        return f'Same size as this time yesterday, {size} m, but more push: {rounded(p)} seconds apart, was {rounded(p0)}.'
    return f'{name} steady at {size} m{gap}.'


def _state(speed, deg):
    """'light', 'offshore', 'strong' (offshore but too much) or 'messy'"""
    if speed <= LIGHT:
        return 'light'
    if rules.in_range(deg, *config.OFFSHORE_WIND):
        return 'offshore' if speed <= config.MAX_OFFSHORE_KN else 'strong'
    return 'messy'


def change(hours, expected, now, wind):
    """The thing worth noticing right now, or None: {'title', 'detail', 'cleaner'}. 'cleaner' means
    a messy wind has just died or swung offshore, which is worth a phone alert if there's swell.

    hours: measured. expected: {hour: knots} from the forecast made the day before.
    wind: the last 20 minutes at the port, {'wind_speed', 'wind_direction'}."""
    speed, deg = wind.get('wind_speed'), wind.get('wind_direction')
    if speed is None:
        return None
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    past = [(this_hour - n * HOUR, hours.get(this_hour - n * HOUR, {})) for n in range(1, 6)]
    past = [(t, r) for t, r in past if r.get('wind_speed') is not None and r.get('wind_direction') is not None]
    messy = [(t, r) for t, r in past if _state(r['wind_speed'], r['wind_direction']) == 'messy']
    fc, last_fc = expected.get(this_hour), expected.get(this_hour - HOUR)
    last = past[0] if past and past[0][0] == this_hour - HOUR else None
    # Two hours running, so one odd reading doesn't count. The port normally reads a couple of
    # knots over the forecast, so "calmer" needs a smaller gap than "windier".
    calmer = (speed <= LIGHT < (fc or 0) and fc - speed >= 3 and last and last[1]['wind_speed'] <= LIGHT
              and (last_fc or 0) - last[1]['wind_speed'] >= 3)
    windier = (fc is not None and last_fc is not None and speed > LIGHT and speed - fc >= 8 and last
               and last[1]['wind_speed'] - last_fc >= 8)
    said = f' The forecast had {rounded(fc)}.' if fc is not None and (calmer or windier) else ''
    at_port = f'{words.sentence(rules.wind_text(speed, deg))}{said}'

    def found(title, detail, cleaner=False):
        return {'title': title, 'detail': detail, 'cleaner': cleaner}

    if messy:
        top_t, top = max(messy, key=lambda m: m[1]['wind_speed'])
        was = (f"It was {rules.wind_text(top['wind_speed'], top['wind_direction'])} at {_hour(top_t)}, "
               f'now {rules.wind_text(speed, deg)}.{said}')
        if speed <= LIGHT and top['wind_speed'] - speed >= 4:
            return found('The wind has dropped off', was, True)
        if len(messy) >= 2 and _state(speed, deg) == 'offshore':
            return found(f'The wind has swung {rules.direction_word(deg)}', was, True)
    if calmer:
        return found('Calmer than forecast', at_port)
    if windier:
        return found('Windier than forecast', at_port)
    lately = [r for _, r in past[:3]]
    if (speed >= LIGHT + 4 and _state(speed, deg) == 'messy' and len(lately) == 3
            and sum(_state(r['wind_speed'], r['wind_direction']) == 'light' for r in lately) >= 2):
        return found('The wind has come up', f'{at_port} It was light before that.')
    return None


def now_title(wind, height, period):
    """'Light east wind, small groundswell'. period: None when the buoy only has chop."""
    speed, deg = wind.get('wind_speed'), wind.get('wind_direction')
    if speed is None and height is None:
        return 'No live readings right now'
    if speed is None:
        air = 'no wind reading'
    elif speed < 1.5:
        air = 'no wind'
    else:
        strength = 'light' if speed <= LIGHT else 'strong' if speed > config.MAX_OFFSHORE_KN else ''
        air = ' '.join(x for x in (strength, rules.direction_word(deg), 'wind') if x)
    if height is None:
        water = 'no buoy reading'
    elif not period:
        water = 'just chop'
    else:
        size = words.size(height).lower()
        water = size if size == 'nearly flat' else f"{size} {'groundswell' if period >= GROUNDSWELL else 'swell'}"
    return words.sentence(f'{air}, {water}', '')
