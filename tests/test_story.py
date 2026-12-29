"""The run-through, replayed over real saved hours (20 to 27 Dec 2026). Run: python tests/test_story.py

saved_hours.txt: epoch hour, port wind knots, direction, wind forecast the day before, buoy height,
real-swell seconds apart (blank when it was only chop)."""
import os
import re
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from unittest import mock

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

app.catch_up = lambda: None   # no network in tests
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
    assert change(26, 9) == 'The wind has swung southwest'
    assert change(27, 9) is None                          # nothing going on: don't invent news


def wind(day, hour):
    seen, now, _ = at(day, hour)
    return story.wind_story(seen, now)


def test_the_wind_reads_as_where_it_came_from_and_when_it_shifted():
    assert wind(24, 9) == 'West overnight up to 8 knots, southeast since 7am up to 6 knots.'
    assert wind(27, 13) == 'West until 8am up to 6 knots, swung through northwest at 8am, east since 10am up to 9 knots.'
    assert wind(24, 22) == 'Southeast until 8pm up to 11 knots, swung through north at 8pm, west since 9pm.'
    assert wind(22, 7) == 'West until 4am up to 28 knots, southwest since 4am up to 11 knots.'   # 28 was the afternoon before
    assert wind(25, 9).endswith('northwest since 11pm up to 16 knots.')      # an hour of light south at 7am isn't news


def test_every_hour_of_the_week_can_be_told():
    spell = re.compile(r'(north\w*|south\w*|east|west|light and shifty|all over the place) (?:overnight|until|since|all day)')
    for t in list(HOURS)[24:]:
        text = story.wind_story({k: v for k, v in HOURS.items() if k <= t}, t + timedelta(minutes=20))
        assert text.endswith('.') and len(text) < 130 and not re.search('None|nan|off the', text), (t, text)
        names = spell.findall(text.lower())
        assert len(names) == len(set(names)), (t, text)          # never "south until 10am, south since 11am"
        under = story.shifts({k: v for k, v in HOURS.items() if k <= t})[-1]['word']
        assert names[-1] == (under or names[-1]), (t, text, under)                   # the arrows say the same


def test_the_directions_under_the_arrows_match_their_angles():
    for t in list(HOURS)[24:]:
        seen = {k: v for k, v in HOURS.items() if t - timedelta(hours=48) < k <= t}
        spells = story.shifts(seen)
        assert all(s['word'] == rules.direction_word(s['deg']) for s in spells)
        assert sum((s['to'] - s['from'] for s in spells), timedelta()) == timedelta(hours=len(seen))
        for a, b in zip(spells, spells[1:]):
            assert a['to'] <= b['from'] and (a['to'] < b['from'] or a['word'] != b['word']), (a, b)


def test_the_port_going_quiet_is_said_not_guessed():
    seen, start, _ = at(27, 9)
    says = {}
    for n in range(0, 26 * 60, 5):                       # no new readings for a day
        says.setdefault(story.wind_story(seen, start + timedelta(minutes=n)), n / 60)
    assert list(says) == ['West until 8am up to 6 knots, northwest since 8am.', 'No wind readings since 10am.', '']
    assert 2 < says['No wind readings since 10am.'] < 3


def test_a_wind_all_over_the_place_has_no_direction():
    rows = [{'wind_speed': 5, 'wind_direction': d} for d in (0, 90, 180, 270)]
    assert rules.wind_mean(rows)['steady'] == 0
    assert rules.wind_mean([{'wind_speed': 5, 'wind_direction': d} for d in (350, 10)])['wind_direction'] in (0, 360)
    now = at(27, 13)[1].replace(minute=0)
    hours = {now - timedelta(hours=n): {'wind_speed': 5, 'wind_direction': 90, 'steady': 0.2} for n in range(5)}
    assert story.wind_story(hours, now) == 'Light and shifty since 9am up to 5 knots.'
    assert [s['word'] for s in story.shifts(hours)] == [None]


def test_one_wind_all_day_and_a_calm():
    now = at(27, 13)[1].replace(minute=0)
    blow = lambda calm: {now - timedelta(hours=n): {'wind_speed': 1, 'wind_direction': 100 * n} if n in calm else
                         {'wind_speed': 25, 'wind_direction': 270 + n % 3 * 5} for n in range(40)}
    assert story.wind_story(blow([]), now) == 'West all day and night up to 25 knots.'
    assert story.wind_story(blow([5]), now) == 'West all day and night up to 25 knots.'       # an hour's lull
    assert story.wind_story(blow([0, 1, 2]), now) == 'West until 11am up to 25 knots, light and shifty since 11am.'
    assert story.wind_story(blow(range(5)), now).startswith('West until 9am')      # on since the night before last
    gap = {t: r for t, r in blow([]).items() if t.hour not in (3, 4, 5)}                      # readings missing
    assert [s['word'] for s in story.shifts(gap)] == ['west'] * 3


def test_numbers_round_the_same_way_as_the_page():
    assert [rules.rounded(v) for v in (12.5, 13.5, 0.49, 7.0)] == ['13', '14', '0', '7']
    assert [rules.rounded(v, 1) for v in (0.25, 0.44, 1.0)] == ['0.3', '0.4', '1.0']


def test_chop_is_not_called_swell():
    seen, now, _ = at(26, 15)
    assert 'no real swell' in story.swell_trend(seen, now)
    seen, now, _ = at(27, 13)
    assert story.swell_trend(seen, now).startswith('Real swell now')
    assert story.swell_gap(seen, now) == 11.5 and story.swell_gap(*at(26, 15)[:2]) is None
    assert 'Real swell now, 0.7 m,' in story.swell_trend(seen, now, latest=0.7)      # the number at the top of the page


def test_gaps_in_the_readings_do_not_break_it():
    now = at(27, 13)[1]
    assert story.wind_story({}, now) == '' and story.swell_trend({}, now) == ''
    assert story.shifts({}) == [] and story.swell_gap({}, now) is None
    assert story.change({}, {}, now, {'wind_speed': None, 'wind_direction': None}) is None
    assert story.change({}, {}, now, {'wind_speed': 5, 'wind_direction': 90}) is None
    silent = {'wind_speed': None, 'wind_direction': None}
    assert story.now_title(silent, None, None) == 'No live readings right now'
    assert story.now_title(silent, 0.5, 9) == 'No wind reading, small swell'


def test_the_title_names_the_wind_and_the_kind_of_swell():
    title = lambda speed, deg, height, period: story.now_title({'wind_speed': speed, 'wind_direction': deg}, height, period)
    assert title(6.7, 105, 0.4, 12) == 'Light east wind, small groundswell'
    assert title(10, 225, 0.8, 9) == 'Southwest wind, medium swell'
    assert title(25, 279, 0.7, None) == 'Strong west wind, just chop'
    assert title(0.4, None, 0.2, 9) == 'No wind, nearly flat'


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


OCEAN = 'Ocean Beach and Waimārama'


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
    assert app.next_look([(ob, days(None, no))], today) == ''


def test_a_sea_breeze_that_never_came_is_worth_a_look():
    """5pm, glassed off with good swell, forecast says the wind comes straight back at 6."""
    assert app.if_wind_holds(*wind_holds((4, 90), (15, 90)))[OCEAN] == '5–9pm'
    assert app.if_wind_holds(*wind_holds((4, 90), (4, 90))) == {}               # already in the forecast
    assert app.if_wind_holds(*wind_holds((15, 90), (15, 90))) == {}             # still windy
    assert app.if_wind_holds(*wind_holds((4, 90), (15, 90), (0.2, 5, 95))) == {}   # no swell


def test_how_long_a_beach_that_is_on_should_last():
    graded, live = wind_holds((4, 90), (4, 90))
    assert app.how_long(graded, [OCEAN], app.if_wind_holds(graded, live)) == 'Should last until 9pm.'
    graded, live = wind_holds((4, 90), (15, 90))                                # the forecast has the wind back at 6
    assert app.how_long(graded, [OCEAN], app.if_wind_holds(graded, live)) == 'Should last until 6pm, longer if the wind stays like this.'
    graded[config.SPOTS[2]['id']] = graded[config.SPOTS[1]['id']][:1] * 1       # another beach, on for this hour only
    graded[config.SPOTS[1]['id']] = wind_holds((4, 90), (4, 90))[0][config.SPOTS[1]['id']]
    assert app.how_long(graded, [OCEAN, 'Stingray Bay'], {}) == \
        'Should last until 9pm at Ocean Beach and Waimārama, 6pm at Stingray Bay.'


def page_at(now, wind_later):
    """The whole page at a moment on 28 Dec, after a calm night. The forecast has enough swell for Ocean
    Beach only, and light wind until 1pm, then wind_later. The buoy's last reading is chop, the ones
    before it swell."""
    def save(t, speed, deg, height, period, direction):
        o = t.astimezone(timezone.utc).isoformat()
        app.store.save_station({'observed_at': o, 'fetched_at': o, 'clarke_speed': speed, 'clarke_direction': deg})
        app.store.save_buoys([{'buoy_id': config.PRIMARY_BUOY, 'observed_at': o, 'fetched_at': o,
                               'wave_height': height, 'peak_period': period, 'wave_direction': direction}])

    app.now_nz, app.store = lambda: now, storage.SQLiteStore(os.path.join(tempfile.mkdtemp(), 't.db'))
    for t, r in HOURS.items():
        if t.day >= 26 and r['height']:
            save(t + timedelta(minutes=5), r['wind_speed'], r['wind_direction'], r['height'], r['period'] or 4, 90)
    t = datetime(2026, 12, 27, 22, 5, tzinfo=NZ)
    while t < now - timedelta(minutes=50):
        save(t, 4, 270, 0.55, 11, 90)
        t += timedelta(hours=1)
    save(now - timedelta(minutes=40), 4, 270, 0.55, 12, 92)
    save(now - timedelta(minutes=10), 4, 270, 0.6, 3, 310)
    save(now - timedelta(minutes=5), 6, 290, 0.6, 3, 310)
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
    assert page['detail'] == 'Light west wind, small swell.'
    assert page['next'] == 'Should last until 1pm.', page['next']
    # the last buoy readings were 3 second chop from the north-west, but there's swell under it
    assert (page['waves']['height'], page['waves']['period']) == (0.6, 11)
    assert page['story']['wind'].endswith('west since 10pm up to 5 knots.') and '0.6 m' in page['story']['swell'], page['story']
    past = [h for h in page['hours'] if h['past']]
    assert len(past) == 48 and all(h['expected'] == 6 and h['surf'] for h in past)
    assert len(page['hours']) == 72 and page['start'].startswith('2026-12-26T07:00') and page['end'].startswith('2026-12-29T07:00')
    assert page['wind_marks'] and page['swell_marks'] and page['shifts'][-1]['word'] in rules.DIRECTIONS + [None]


def test_the_dawn_look_counts_the_hour_that_is_just_getting_light():
    page = page_at(datetime(2026, 12, 28, 5, 5, tzinfo=NZ), (15, 90))
    assert page['next'] == 'Potential today: Ocean Beach and Waimārama 5am–1pm.', page['next']


def test_an_evening_that_gets_dark_early_in_the_hour():
    """Last light at 8:21pm, and it's 8:10: still on, until the end of this hour. Then done for the day."""
    with mock.patch.object(config, 'LAST_LIGHT_MIN', -20):
        page = page_at(datetime(2026, 12, 28, 20, 10, tzinfo=NZ), (4, 270))
        assert page['title'].startswith('Potential now') and page['next'] == 'Should last until 9pm.', page['next']
        page = page_at(datetime(2026, 12, 28, 20, 25, tzinfo=NZ), (4, 270))
        assert not page['title'].startswith('Potential now') and 'today' not in page['next'], page['next']


def test_the_page_and_the_map_show_the_same_wind():
    """4 knots from 270 and 6 from 290 in the last 20 minutes: one number, everywhere it's shown."""
    page = page_at(datetime(2026, 12, 28, 6, 10, tzinfo=NZ), (15, 90))
    with mock.patch.object(app.winds, 'latest', lambda: {}):
        port, = app.app.test_client().get('/api/winds').get_json()['stations']
    assert page['wind']['text'] == port['text'] == 'west 282°, 5 knots', (page['wind'], port)
    assert (page['wind']['speed'], page['wind']['direction']) == (port['speed'], port['direction'])


def test_the_first_look_matches_the_time_of_day():
    for hour, sky in ((12, 'class="wait"'), (2, 'class="wait night"')):
        app.now_nz = lambda: datetime(2026, 12, 28, hour, tzinfo=NZ)
        html = app.app.test_client().get('/').get_data(as_text=True)
        assert f'<body {sky}>' in html and '{{' not in html and '{%' not in html


def test_the_page_when_it_glasses_off_against_the_forecast():
    page = page_at(datetime(2026, 12, 28, 17, 10, tzinfo=NZ), (15, 90))
    assert page['title'] == 'Potential now at Ocean Beach and Waimārama'
    assert page['detail'] == 'Light west wind, small swell.', page['detail']
    assert page['next'] == 'Should last until 6pm, longer if the wind stays like this.', page['next']


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for f in tests:
        f()
        print('ok ', f.__name__)
    print(f'{len(tests)} passed')
