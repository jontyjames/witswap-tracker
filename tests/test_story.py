"""The run-through, replayed over real saved hours (20 to 27 Dec 2026). Run: python tests/test_story.py

saved_hours.txt: epoch hour, port wind knots, direction, wind forecast the day before, buoy height,
real-swell seconds apart (blank when it was only chop)."""
import os
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ['RUN_SCHEDULER'] = 'false'
os.environ['SUPABASE_URL'] = ''
os.environ['SQLITE_PATH'] = os.path.join(tempfile.mkdtemp(), 'test.db')

import app    # noqa: E402
import config  # noqa: E402
import rules  # noqa: E402
import storage  # noqa: E402
import story  # noqa: E402
import sun  # noqa: E402

NZ = sun.NZ_TZ
HOURS, EXPECTED = {}, {}
for row in open(os.path.join(HERE, 'saved_hours.txt')).read().strip().split(';'):
    e, speed, deg, fc, height, period = [float(x) if x else None for x in row.split(',')]
    t = datetime.fromtimestamp(e * 3600, timezone.utc).astimezone(NZ)
    HOURS[t] = {'wind_speed': speed, 'wind_direction': deg, 'height': height, 'period': period}
    EXPECTED[t] = fc


def at(day, hour):
    """What was known at 20 past the hour that day: (hours so far, now, the wind now)."""
    now = datetime(2026, 12, day, hour, 20, tzinfo=NZ)
    return {t: r for t, r in HOURS.items() if t <= now}, now, HOURS[now.replace(minute=0)]


def change(day, hour):
    seen, now, wind = at(day, hour)
    return (story.change(seen, EXPECTED, now, wind) or {}).get('title')


def test_the_wind_story_matches_what_happened():
    assert change(21, 10) == 'Windier than forecast'      # 30 knots, forecast 10
    assert change(23, 17) == 'Calmer than forecast'       # 6 knots, forecast 9
    assert change(24, 19) == 'The wind has dropped off'   # 11 at 5pm, then 4
    assert change(25, 12) == 'Calmer than forecast'       # 6 knots, forecast 14
    assert change(26, 9) == 'The wind has gone offshore'
    assert change(27, 9) is None                          # nothing going on: don't invent news


def test_days_read_as_sentences():
    seen, now, _ = at(25, 18)
    days = story.days(seen, {}, now)
    assert days['yesterday'].startswith('Light until 5pm, then a sea breeze up to 11 knots until 7pm, then light.')
    assert days['today'].startswith('Light until 1pm, then a sea breeze up to 11 knots until 3pm, then light.')
    assert days['tomorrow'] == ''


def test_every_hour_of_the_week_can_be_told():
    for t in list(HOURS)[24:]:
        seen = {k: v for k, v in HOURS.items() if k <= t}
        days = story.days(seen, {k: v for k, v in HOURS.items() if k > t}, t + timedelta(minutes=20))
        assert days['yesterday'] and days['today'], t
        assert all(s.count(', then ') <= 4 and 'None' not in s and 'nan' not in s for s in days.values()), (t, days)


def test_chop_is_not_called_swell():
    seen, now, _ = at(26, 15)
    assert 'no real swell' in story.swell_trend(seen, now)
    seen, now, _ = at(27, 13)
    assert story.swell_trend(seen, now).startswith('Real swell now')


def test_gaps_in_the_readings_do_not_break_it():
    now = at(27, 13)[1]
    assert story.wind_line({}) == '' and story.swell_trend({}, now) == ''
    assert story.change({}, {}, now, {'wind_speed': None, 'wind_direction': None}) is None
    assert story.change({}, {}, now, {'wind_speed': 5, 'wind_direction': 90}) is None
    silent = {'wind_speed': None, 'wind_direction': None}
    assert story.now_title(silent, None, False) == 'No live readings right now'
    assert story.now_title(silent, 0.5, True) == 'No wind reading, small swell'


def test_sunrise_and_sunset():
    for d, rise, down in ((date(2026, 12, 27), '05:44', '20:41'), (date(2026, 6, 21), '07:32', '16:55')):
        for got, want in zip(sun.times(d), (rise, down)):
            h, m = map(int, want.split(':'))
            assert abs(got.hour * 60 + got.minute - h * 60 - m) <= 2, (d, got)


def test_evenings_count_but_the_phone_stays_quiet_before_six():
    night = datetime(2026, 12, 27, 20, 0, tzinfo=NZ)
    assert rules.is_light_hour(night) and not rules.is_light_hour(night + timedelta(hours=1))
    dawn = datetime(2026, 12, 27, 5, 40, tzinfo=NZ)
    assert rules.is_daylight(dawn) and not app.can_buzz(dawn) and app.can_buzz(dawn + timedelta(minutes=20))


def test_day_ahead_forecast_is_the_one_made_the_day_before():
    s = storage.SQLiteStore(os.path.join(tempfile.mkdtemp(), 't.db'))
    t = datetime(2026, 12, 27, 9, tzinfo=NZ)      # still the 26th in UTC
    for issued, speed in (('2026-12-25', 3), ('2026-12-26', 14), ('2026-12-27', 6)):
        s.save_forecast([{'valid_time': t.astimezone(timezone.utc).isoformat(), 'issued_on': issued, 'wind_speed': speed}])
    span = (t - timedelta(hours=1), t + timedelta(hours=1))
    assert [r['wind_speed'] for r in s.forecast_day_ahead(*span)] == [14]
    assert [r['wind_speed'] for r in s.forecast_between(*span)] == [6]


def wind_holds(now_wind, forecast_wind, swell=(1.4, 13, 95)):
    """Ocean Beach at 5pm with this wind now and this wind forecast for the evening."""
    now = datetime(2026, 12, 27, 17, 10, tzinfo=NZ)
    live = {'time': now, 'wind': dict(zip(('wind_speed', 'wind_direction'), now_wind))}
    graded = {}
    for spot in config.SPOTS:
        graded[spot['id']] = []
        for n in range(4):
            t = now.replace(minute=0) + timedelta(hours=n)
            cond = {**dict(zip(('height', 'period', 'direction'), swell)), 'surf': rules.surf_height([swell[:2]]),
                    **(live['wind'] if n == 0 else dict(zip(('wind_speed', 'wind_direction'), forecast_wind)))}
            graded[spot['id']].append({'t': t, 'cond': cond, **rules.evaluate(spot, cond, t)})
    return graded, live


def test_the_next_day_with_potential_and_any_maybe_today():
    today = date(2026, 12, 27)
    ob, aw = config.SPOTS[1], config.SPOTS[0]
    call = lambda status, when, reason='': {'status': status, 'when': when, 'reason': reason}
    days = lambda *calls: [(today + timedelta(days=n), c) for n, c in enumerate(calls)]
    maybe, good, no = call('maybe', '6–9pm', 'Weak swell'), call('cooking', '5am–1pm'), call('no', None, 'Too small')
    assert app.next_look([(ob, days(maybe, good)), (aw, days(no, good))], today) == \
        (f"Maybe today: {ob['name']} 6–9pm (weak swell). "
         f"Potential tomorrow: {ob['name']} 5am–1pm, {aw['name']} 5am–1pm.")
    assert app.next_look([(ob, days(good, maybe))], today) == f"Potential today: {ob['name']} 5am–1pm."
    assert app.next_look([(ob, days(no, no, maybe))], today) == f"Maybe Tuesday: {ob['name']} 6–9pm (weak swell)."
    assert app.next_look([(ob, days(None, no))], today) == 'No beach is lining up for the next few days.'


def test_a_sea_breeze_that_never_came_is_worth_a_look():
    """5pm, glassed off with good swell, forecast says the wind comes straight back at 6."""
    assert 'Ocean Beach and Waimārama 5–9pm' in app.if_wind_holds(*wind_holds((4, 90), (15, 90)))
    assert app.if_wind_holds(*wind_holds((4, 90), (4, 90))) == ''               # already in the forecast
    assert app.if_wind_holds(*wind_holds((15, 90), (15, 90))) == ''             # still windy
    assert app.if_wind_holds(*wind_holds((4, 90), (15, 90), (0.2, 5, 95))) == ''   # no swell


def page_at(now, wind_later):
    """The whole page at a moment on 28 Dec, after a calm night. The forecast has enough swell for
    Ocean Beach only, light
    wind until 1pm, then wind_later. The buoy's last reading is chop, the one before it swell."""
    def save(t, speed, deg, height, period, direction):
        o = t.astimezone(timezone.utc).isoformat()
        app.store.save_station({'observed_at': o, 'fetched_at': o, 'clarke_speed': speed, 'clarke_direction': deg})
        app.store.save_buoys([{'buoy_id': config.PRIMARY_BUOY, 'observed_at': o, 'fetched_at': o,
                               'wave_height': height, 'peak_period': period, 'wave_direction': direction}])

    app.now_nz, app.catch_up = lambda: now, lambda: None
    for t, r in HOURS.items():
        if t.day >= 26 and r['height']:
            save(t + timedelta(minutes=5), r['wind_speed'], r['wind_direction'], r['height'], r['period'] or 4, 90)
    t = datetime(2026, 12, 27, 22, 5, tzinfo=NZ)
    while t < now - timedelta(minutes=50):
        save(t, 4, 270, 0.55, 11, 90)
        t += timedelta(hours=1)
    save(now - timedelta(minutes=40), 4, 270, 0.55, 12, 92)
    save(now - timedelta(minutes=10), 4, 270, 0.6, 3, 310)
    start = datetime(2026, 12, 26, tzinfo=NZ)
    rows = []
    for n in range(144):
        t = start + timedelta(hours=n)
        speed, deg = (4, 270) if t.hour < 13 else wind_later
        rows.append({'valid_time': t, 'wave_height': 0.7, 'swell_height': 0.7, 'swell_period': 8.5, 'swell_direction': 95,
                     'secondary_swell_height': None, 'secondary_swell_period': None, 'secondary_swell_direction': None,
                     'wind_speed': speed, 'wind_direction': deg})
    app.forecasts.update(rows={'bay': rows, 'coast': rows}, tried=time.monotonic())
    app.store.save_forecast([{'valid_time': r['valid_time'].astimezone(timezone.utc).isoformat(), 'wind_speed': 6,
                              'issued_on': (r['valid_time'].date() - timedelta(days=1)).isoformat()} for r in rows[:72]])
    return app.app.test_client().get('/api/page').get_json()


def test_the_page_at_six_in_the_morning():
    page = page_at(datetime(2026, 12, 28, 6, 10, tzinfo=NZ), (15, 90))
    assert page['title'] == 'Potential now at Ocean Beach and Waimārama'
    assert page['detail'] == 'Light wind, small swell.'
    assert page['next'] == 'Potential today: Ocean Beach and Waimārama 6am–1pm.', page['next']
    # the last buoy reading was 3 second chop from the north-west, but there's swell under it
    assert (page['waves']['height'], page['waves']['period'], page['waves']['from']) == (0.6, 12, 'east')
    assert page['days']['yesterday'] and page['days']['today'].startswith('Light overnight.')
    past = [h for h in page['hours'] if h['past']]
    assert len(past) == 31 and all(h['expected'] == 6 and h['coast'] for h in past)


def test_the_page_when_it_glasses_off_against_the_forecast():
    page = page_at(datetime(2026, 12, 28, 17, 10, tzinfo=NZ), (15, 90))
    assert page['title'] == 'Potential now at Ocean Beach and Waimārama'
    assert page['detail'].startswith('Calmer than forecast') or page['detail'].startswith('Light wind')
    assert page['next'] == 'Worth a look if the wind stays like this: Ocean Beach and Waimārama 5–9pm.', page['next']


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for f in tests:
        f()
        print('ok ', f.__name__)
    print(f'{len(tests)} passed')
