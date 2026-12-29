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


def wind(speed, deg):
    """{'level': 'clean', 'soso' or 'messy', 'text'}. Clean uses the same limits as the spot rules."""
    if speed is None:
        return {'level': None, 'text': 'no wind reading'}
    clean, _ = rules.wind_ok(speed, deg)
    offshore = rules.in_range(deg, *config.OFFSHORE_WIND)
    side = 'off the land' if offshore else 'off the sea' if rules.in_range(deg, 20, 160) else 'across the beach'
    level = 'clean' if clean else 'soso' if speed <= config.BREEZE_KN else 'messy'
    strength = 'light ' if speed <= config.LIGHT_WIND_KN else 'strong ' if offshore and not clean else ''
    return {'level': level, 'text': f'{strength}wind {side}'}


def swell_line(h, p, deg):
    if not h or h < 0.1:
        return 'No swell'
    gap = f', {p:.0f} seconds apart' if p else ''
    frm = f' from the {rules.direction_word(deg)}' if deg is not None else ''
    return f"{'Tiny' if h < 0.3 else size(h)} swell{frm} ({h:.1f} m{gap})"


def conditions_line(c):
    return (f"{swell_line(c.get('height'), c.get('period'), c.get('direction'))} "
            f"with {wind(c.get('wind_speed'), c.get('wind_direction'))['text']}")


def beach_line(spot, call):
    """One beach in a phone alert: 'Awatoto: maybe (weak swell). Medium swell from the east (0.9 m, ...).'"""
    why = f" ({reason(call['checks']).lower()})" if call['status'] != 'cooking' else ''
    c = call['cond']
    return (f"{spot['name']}: {STATUS[call['status']].lower()}{why}. "
            f"{swell_line(c['height'], c['period'], c['direction'])}.")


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
