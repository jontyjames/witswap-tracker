"""Plain-English wording. Everything a person reads on the page or phone is built here,
so someone who knows nothing about swell or wind can follow it."""
import config
import rules
from rules import rounded

STATUS = {'cooking': 'Potential', 'maybe': 'Maybe', 'no': 'Not likely'}
# Why a spot isn't lining up, shortest useful version. Most important first.
REASONS = [('Swell', 'Too small'), ('Period', 'Weak swell'), ('Direction', 'Wrong angle'),
           ('Wind', 'Wrong wind'), ('Tide', 'Wrong tide')]


def sentence(s, end='.'):
    return s[:1].upper() + s[1:] + end


def size(h):
    if h is None:
        return 'Unknown'
    return ('Nearly flat' if h < 0.3 else 'Small' if h < 0.75 else 'Medium' if h < 1.25
            else 'Solid' if h < 2 else 'Big')


def wind(speed, deg):
    """{'level': 'clean', 'soso' or 'messy', 'text': 'east 104°, 6 knots'}. Clean uses the same limits
    as the spot rules."""
    clean, text = rules.wind_ok(speed, deg)
    level = None if speed is None else 'clean' if clean else 'soso' if speed <= config.BREEZE_KN else 'messy'
    return {'level': level, 'text': text}


def swell_line(c, spot=None):
    """'Small swell from the east (0.7 m, 11 seconds apart)', or for a beach that's judged by the size it
    stands up to: 'About 0.9 m on the beach from the east, 14 seconds apart'"""
    h, p, deg = c.get('height'), c.get('period'), c.get('direction')
    if not h or h < 0.1:
        return 'No swell'
    gap = f', {rounded(p)} seconds apart' if p else ''
    frm = f' from the {rules.direction_word(deg)}' if deg is not None else ''
    if spot and 'min_surf' in spot and c.get('surf'):
        return f"About {rounded(c['surf'], 1)} m on the beach{frm}{gap}"
    return f"{'Tiny' if h < 0.3 else size(h)} swell{frm} ({rounded(h, 1)} m{gap})"


def conditions_line(c, spot=None):
    return f"{swell_line(c, spot)}. Wind {wind(c.get('wind_speed'), c.get('wind_direction'))['text']}"


def beach_line(spot, call):
    """One beach in a phone alert: 'Awatoto: maybe (weak swell). Medium swell from the east (0.9 m, ...).'"""
    why = f" ({reason(call['checks']).lower()})" if call['status'] != 'cooking' else ''
    return f"{spot['name']}: {STATUS[call['status']].lower()}{why}. {swell_line(call['cond'], spot)}."


def hour(dt):
    return f"{dt.hour % 12 or 12}{'am' if dt.hour < 12 else 'pm'}"


def hours(start, end):
    a, b = hour(start), hour(end)
    return f'{a[:-2]}–{b}' if a[-2:] == b[-2:] else f'{a}–{b}'


def day(date, today):
    n = (date - today).days
    return {-1: 'Yesterday', 0: 'Today', 1: 'Tomorrow'}.get(n, date.strftime('%A'))


def reason(checks):
    """The main thing stopping a spot, in a couple of words."""
    failed = {c['name']: c for c in checks if not c['ok']}
    for name, text in REASONS:
        if name in failed:
            return failed[name].get('short') or text
    return ''
