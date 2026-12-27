"""Plain-English wording. Everything a person reads on the page or phone is built here,
so someone who knows nothing about swell or wind can follow it."""
import config
import rules

STATUS = {'cooking': 'Potential', 'maybe': 'Maybe', 'no': 'Not likely'}
# Why a spot isn't lining up, shortest useful version. Most important first.
REASONS = [('Swell', 'Too small'), ('Period', 'Weak swell'), ('Direction', 'Wrong angle'),
           ('Wind', 'Wrong wind'), ('Tide', 'Wrong tide')]


def size(h):
    if h is None:
        return 'Unknown'
    return ('Nearly flat' if h < 0.3 else 'Small' if h < 0.75 else 'Medium' if h < 1.25
            else 'Solid' if h < 2 else 'Big')


def push(p):
    """What the seconds between waves mean."""
    if p is None:
        return 'choppy, no real swell'
    return ('weak and choppy' if p < 7 else 'soft, not much push' if p < 9.5
            else 'some push' if p < 12 else 'strong push')


def wind(speed, deg):
    """{'clean': good for surfing?, 'short', 'text'}. Same limits as the spot rules."""
    if speed is None:
        return {'clean': None, 'short': 'No data', 'text': 'no wind reading'}
    clean, _ = rules.wind_ok(speed, deg)
    offshore = rules.in_range(deg, *config.OFFSHORE_WIND)
    side = 'off the land' if offshore else 'off the sea' if rules.in_range(deg, 20, 160) else 'across the beach'
    if speed <= config.LIGHT_WIND_KN:
        return {'clean': clean, 'short': 'Light', 'text': f'light wind {side}'}
    if offshore:
        return {'clean': clean, 'short': 'Offshore' if clean else 'Too windy',
                'text': f'wind {side}' if clean else f'strong wind {side}'}
    return {'clean': clean, 'short': 'Onshore' if side == 'off the sea' else 'Cross-shore', 'text': f'wind {side}'}


def swell_line(h, p, deg):
    if not h or h < 0.1:
        return 'No swell'
    gap = f', {p:.0f} seconds apart' if p else ''
    frm = f' from the {rules.direction_word(deg)}' if deg is not None else ''
    return f'{size(h)} swell{frm} ({h:.1f} m{gap})'


def conditions_line(c):
    return (f"{swell_line(c.get('height'), c.get('period'), c.get('direction'))} "
            f"with {wind(c.get('wind_speed'), c.get('wind_direction'))['text']}")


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
