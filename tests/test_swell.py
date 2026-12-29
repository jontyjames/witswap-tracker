"""Swell-picking, spot-rule and page tests. Run: python -m pytest tests  (or: python tests/test_swell.py)"""
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['RUN_SCHEDULER'] = 'false'
os.environ['SUPABASE_URL'] = ''
os.environ['SQLITE_PATH'] = os.path.join(tempfile.mkdtemp(), 'test.db')

import app    # noqa: E402
import config  # noqa: E402
import rules  # noqa: E402
import storage  # noqa: E402
import winds  # noqa: E402

NZ = ZoneInfo('Pacific/Auckland')
AWATOTO = next(s for s in config.SPOTS if s['id'] == 'awatoto')
WAIMARAMA = next(s for s in config.SPOTS if s['id'] == 'waimarama')
T = datetime(2026, 12, 10, 15, 0, tzinfo=NZ)   # incoming tide (low 13:37, high 19:40)
app.now_nz = lambda: T          # the same moment every run, whatever the real tide is doing
app.catch_up = lambda: None     # no network in tests


def buoy_rows(*readings):
    """readings: (buoy_id, height, period, direction), all observed 10 min before T."""
    out = {}
    for bid, h, p, d in readings:
        out.setdefault(bid, []).append({'buoy_id': bid, 'observed_at': (T - timedelta(minutes=10)).isoformat(),
                                        'wave_height': h, 'peak_period': p, 'wave_direction': d})
    return out


def forecast_row(swell, secondary=(None, None, None), wind=(None, None)):
    (h, p, d), (h2, p2, d2) = swell, secondary
    return {'swell_height': h, 'swell_period': p, 'swell_direction': d,
            'secondary_swell_height': h2, 'secondary_swell_period': p2, 'secondary_swell_direction': d2,
            'wave_height': h, 'wind_speed': wind[0], 'wind_direction': wind[1]}


def conditions(sw, wind_speed, wind_dir):
    return {'height': sw['height'], 'period': sw['period'], 'direction': sw['direction'], 'surf': sw.get('surf'),
            'wind_speed': wind_speed, 'wind_direction': wind_dir}


def test_clean_easterly_swell_trusts_the_buoy():
    sw = app.pick_swell(buoy_rows(('TAS06922', 1.3, 12.5, 95)), rules.forecast_swell(
        forecast_row((1.0, 9, 95))), T)
    assert sw['kind'] == 'buoy' and sw['height'] == 1.3 and sw['direction'] == 95


def test_offshore_day_with_real_swell_is_not_thrown_away():
    """Awatoto's best day: E ground swell, NW wind dragging the buoy's average direction to 300."""
    fc = rules.forecast_swell(forecast_row((1.0, 9, 95)))
    sw = app.pick_swell(buoy_rows(('TAS06922', 1.2, 12, 300)), fc, T)
    assert sw['kind'] == 'chop-skewed'
    assert sw['period'] == 12 and sw['direction'] == 95 and sw['height'] == 1.0
    res = rules.evaluate(AWATOTO, conditions(sw, 12, 315), T)
    assert res['status'] != 'no', res


def test_todays_nw_chop_is_not_swell():
    """10 Dec 2026: strong NW, buoy B 13.3 s from NNW, forecast swell tiny. Waimarama was a false 'maybe'."""
    fc = rules.forecast_swell(forecast_row((0.26, 4.7, 65), (0.12, 6.8, 138)))
    sw = app.pick_swell(buoy_rows(('TAS00170', 0.72, 2.9, 331), ('TAS06922', 0.64, 13.3, 336)), fc, T)
    assert sw['kind'] == 'forecast'
    assert rules.evaluate(WAIMARAMA, conditions(sw, 18, 315), T)['status'] == 'no'
    assert 'wind chop' in app.describe_swell(sw)


def test_silent_buoy_is_not_called_chop():
    rows = buoy_rows(('TAS00170', 0.5, 3, 320))
    rows['TAS00170'][0]['observed_at'] = (T - timedelta(hours=5)).isoformat()
    sw = app.pick_swell(rows, rules.forecast_swell(forecast_row((0.3, 5, 90))), T)
    assert 'No recent buoy reading' in app.describe_swell(sw)


def test_forecast_ignores_swell_from_outside_the_window():
    sw = rules.forecast_swell(forecast_row((1.5, 10, 300), (0.5, 9, 100)))
    assert sw['height'] == 0.5 and sw['direction'] == 100


def test_the_strongest_swell_gives_its_name_not_the_tallest():
    """0.45 m of 12 second groundswell does more on a beach than 0.6 m of 6 second windswell on top of it."""
    sw = rules.forecast_swell(forecast_row((0.6, 5, 95), (0.45, 10, 120)))
    assert sw['direction'] == 120 and sw['period'] > 10 and sw['height'] == 0.75


def test_size_on_the_beach_grows_with_the_gap_between_waves():
    size = lambda *trains: rules.surf_height(trains)
    assert size() == 0 and size((0.4, None)) == 0
    assert size((0.4, 8)) < size((0.4, 11)) < size((0.4, 14)) < 1.1
    assert size((0.4, 14)) < size((0.4, 14), (0.4, 7)) < size((0.8, 14))
    # what it gave on the days that were surfed, and the smallest that counts
    least = WAIMARAMA['min_surf']
    assert size((0.42, 12)) < least <= size((0.45, 12.5))


def test_no_swell_anywhere():
    sw = app.pick_swell(buoy_rows(('TAS06922', 0.5, 3, 320)), rules.forecast_swell(forecast_row((None, None, None))), T)
    assert sw['kind'] == 'forecast' and sw['period'] is None
    assert app.describe_swell(sw).startswith('No swell')


def test_feed_mirrored_buoy_ids_are_kept_once():
    import scraper
    rows = [{'DateReading': '2026-12-20T16:40:00', 'CurrentBuoy': 'TAS00170', 'SignificantWaveHeight': 0.32,
             'PeakEnergyPeriod': 11.1, 'MeanTrueDirection': 184},
            {'DateReading': '2026-12-20T16:40:00', 'CurrentBuoy': 'TAB00140', 'SignificantWaveHeight': 0.32,
             'PeakEnergyPeriod': 11.1, 'MeanTrueDirection': 184},
            {'DateReading': '2026-12-20T16:10:00', 'CurrentBuoy': 'TAS00170', 'SignificantWaveHeight': 0.42,
             'PeakEnergyPeriod': 11.1, 'MeanTrueDirection': 222}]
    out = scraper.parse_waves(rows)
    assert out == scraper.parse_waves([rows[1], rows[0], rows[2]])  # same result whichever ID comes first
    assert [(b['buoy_id'], b['observed_at'].hour, b['observed_at'].minute) for b in out] == \
        [('TAS00170', 16, 10), ('TAS00170', 16, 40)]
    assert out[0]['observed_at'].utcoffset().total_seconds() == 13 * 3600  # NZDT


def page_with(swell, wind=(5, 280)):
    """The page data when every forecast hour, at both points, has this swell and wind."""
    now = app.now_nz().replace(minute=0, second=0, microsecond=0)
    start = now.replace(hour=0) - timedelta(days=1)
    rows = [{'valid_time': start + timedelta(hours=n), **forecast_row(swell, wind=wind)} for n in range(120)]
    app.forecasts.update(rows={'bay': rows, 'coast': rows}, tried=time.monotonic())
    r = app.app.test_client().get('/api/page')
    assert r.status_code == 200
    return r.get_json()


def test_south_swell_is_cut_down_at_ocean_beach_but_easterly_is_not():
    south = rules.forecast_swell(forecast_row((1.0, 9, 177)), WAIMARAMA)
    east = rules.forecast_swell(forecast_row((1.0, 9, 100)), WAIMARAMA)
    assert 0.4 < south['height'] < 0.55 and east['height'] == 1.0
    assert rules.forecast_swell(forecast_row((1.0, 9, 177)), AWATOTO)['height'] == 1.0


def test_quiet_days_say_so():
    page = page_with((0.2, 5, 90))
    assert page['next'] == 'No beach is lining up for the next few days.'
    assert [d['text'] for d in page['later']] == ['nothing lining up'] * 2
    assert len(page['hours']) == 72 and page['hours'][-1]['wind'] == 5


def test_good_day_is_called_potential_with_hours():
    page = page_with((1.4, 10, 95))
    ahead = [h['spots']['waimarama'] for h in page['hours'] if not h['past']]
    assert len(ahead) == 24 and {s for s in ahead if s} == {'cooking'}
    assert 'potential at Ocean Beach and Waimārama' in page['later'][0]['text']


def test_page_survives_with_nothing_live():
    page = page_with((1.4, 10, 95))     # the test database is empty: no buoy, no wind station
    assert not page['wind'] and not page['waves']
    assert page['title'] == 'No live readings right now'
    assert page['story'] == {'wind': '', 'swell': ''} and page['hours'][-1]['wind'] == 5
    app.forecasts.update(rows={}, tried=time.monotonic())    # and now no forecast either
    page = app.app.test_client().get('/api/page').get_json()
    assert page['hours'][-1]['wind'] is None and len(page['hours']) == 72


def test_the_page_works_at_every_hour_of_the_day():
    seen = set()
    for n in range(48):
        with mock.patch.object(app, 'now_nz', lambda: T.replace(hour=n // 2, minute=5 + n % 2 * 50)):
            page = page_with((1.4, 12, 95))     # no wind station here, so only Stingray Bay can be on
        assert len(page['hours']) == 72 and sum(h['past'] for h in page['hours']) == 48
        on = page['title'].startswith('Potential now')
        assert page['next'].startswith('Should last until ') == on, page['next']
        seen.add(on)
    assert seen == {True, False}


def test_the_weekends_the_clocks_change():
    """2am comes round twice on 4 April 2027, and never comes on 26 September."""
    for now in (datetime(2027, 4, 4, 12, 10, tzinfo=NZ), datetime(2027, 9, 26, 12, 10, tzinfo=NZ)):
        store = storage.SQLiteStore(os.path.join(tempfile.mkdtemp(), 't.db'))
        for n in range(90):
            o = (now.astimezone(timezone.utc) - timedelta(minutes=30 * n)).isoformat()
            store.save_station({'observed_at': o, 'fetched_at': o, 'clarke_speed': 5, 'clarke_direction': 270})
        with mock.patch.multiple(app, now_nz=lambda: now, store=store):
            page = page_with((1.4, 12, 95))
        times = [datetime.fromisoformat(h['t']) for h in page['hours']]
        assert len(times) == 72 and {b - a for a, b in zip(times, times[1:])} == {timedelta(hours=1)}
        marks = [m[0] for m in page['wind_marks']]
        assert marks == sorted(marks) and marks[-1] == 47 * 60 and marks[0] == 47 * 60 - 89 * 30


def test_nobody_ever_reads_the_word_cooking():
    page = page_with((1.4, 10, 95))
    del page['hours']                            # the drawing data keeps its internal codes
    text = json.dumps(page).replace('"status": "cooking"', '')
    assert 'cooking' not in text.lower() and 'off the land' not in text
    sent = []
    app.alerts.send = lambda title, body='', **kw: sent.append(f'{title} {body}') or True
    app.morning_digest()
    assert all('cooking' not in s.lower() for s in sent)


def test_a_near_miss_never_reads_like_a_pass():
    checks = {c['name']: c for c in rules.evaluate(AWATOTO, conditions(
        {'height': 0.76, 'period': 11.6, 'direction': 90}, 5, 280), T)['checks']}
    assert not checks['Swell']['ok'] and checks['Swell']['detail'] == 'just under 0.8 m'
    assert not checks['Period']['ok'] and checks['Period']['detail'] == 'just under 12 seconds'


def test_a_process_split_off_mid_job_can_still_fetch():
    app.poll_lock.acquire()
    app.forecast_lock.acquire()
    app.reset_after_fork()
    assert not app.poll_lock.locked() and not app.forecast_lock.locked()
    row = {'valid_time': app.now_nz(), **forecast_row((1.0, 9, 95), wind=(5, 280))}
    app.forecast.fetch = lambda: {'bay': [row], 'coast': [row]}
    assert len(app.current_forecast('coast')) == 1 and app.status['last_forecast']


def test_forecast_over_an_hour_old_is_replaced():
    old = {'valid_time': app.now_nz(), **forecast_row((0.3, 5, 90), wind=(5, 280))}
    new = {**old, 'swell_height': 1.7}
    app.forecasts.update(rows={'bay': [old], 'coast': [old]}, tried=time.monotonic() - 4000)
    app.forecast.fetch = lambda: {'bay': [new], 'coast': [new]}
    app.current_forecast('coast')   # hands back the old one and starts the refresh
    deadline = time.monotonic() + 5
    while app.current_forecast('coast')[0]['swell_height'] != 1.7 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert app.current_forecast('coast')[0]['swell_height'] == 1.7


def test_first_look_after_a_quiet_night_waits_for_the_new_forecast():
    old = {'valid_time': app.now_nz(), **forecast_row((0.3, 5, 90), wind=(5, 280))}
    new = {**old, 'swell_height': 1.7}
    app.forecasts.update(rows={'bay': [old], 'coast': [old]}, tried=time.monotonic() - 6 * 3600)

    def slow():
        time.sleep(0.3)
        return {'bay': [new], 'coast': [new]}

    def down():
        raise OSError('forecast site is down')
    app.forecast.fetch = slow
    with mock.patch.object(app, 'store', storage.SQLiteStore(os.path.join(tempfile.mkdtemp(), 't.db'))):
        assert app.current_forecast('coast')[0]['swell_height'] == 1.7
        app.forecasts['tried'] = time.monotonic() - 6 * 3600
        app.forecast.fetch = down
        assert app.current_forecast('coast')[0]['swell_height'] == 1.7   # keeps the last one it had


def test_a_failed_forecast_never_passes_bay_swell_off_as_ocean_beach():
    now, fetches = app.now_nz(), []
    store = storage.SQLiteStore(os.path.join(tempfile.mkdtemp(), 't.db'))
    store.save_forecast([{'valid_time': app.iso_utc(now + timedelta(hours=n)), 'issued_on': now.date().isoformat(),
                          **forecast_row((0.3, 9, 90), wind=(5, 280))} for n in range(30)])

    def down():
        fetches.append(1)
        raise OSError('forecast site is down')
    app.forecast.fetch = down
    app.forecasts.update(rows={}, tried=float('-inf'))
    with mock.patch.object(app, 'store', store):
        assert app.current_forecast('bay') and app.current_forecast('coast') == [] and len(fetches) == 1
        page = app.app.test_client().get('/api/page').get_json()
    assert "Can't load the Ocean Beach forecast" in page['next'] and 'No beach' not in page['next']
    assert page['forecast_ok'] is False and page['later'] == []
    assert app.status['forecast_error'] == 'OSError'

    # once Ocean Beach's own forecast has been saved, a restart with the site down uses that
    store.save_forecast([{'valid_time': app.iso_utc(now + timedelta(hours=n)), 'issued_on': now.date().isoformat(),
                          **forecast_row((1.4, 10, 95), wind=(5, 280))} for n in range(-3, 60)], 'coast')
    app.forecasts.update(rows={}, tried=float('-inf'))
    with mock.patch.object(app, 'store', store):
        page = app.app.test_client().get('/api/page').get_json()
    assert page['forecast_ok'] and 'Ocean Beach' in page['next'] and "Can't" not in page['next'], page['next']


def test_two_people_opening_the_page_share_one_forecast_fetch():
    row, fetches = {'valid_time': app.now_nz(), **forecast_row((1.0, 9, 95), wind=(5, 280))}, []

    def slow():
        fetches.append(1)
        time.sleep(0.3)
        return {'bay': [row], 'coast': [row]}
    app.forecast.fetch = slow
    app.forecasts.update(rows={}, tried=float('-inf'))
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(app.current_forecast, ['coast'] * 3))
    assert [len(rows) for rows in got] == [1, 1, 1] and len(fetches) == 1
    assert app.status['forecast_error'] is None
    assert app.store.forecast_between(row['valid_time'] - timedelta(hours=1), row['valid_time'] + timedelta(hours=1), 'coast')


def test_wind_station_pages_are_read():
    tangoio = winds.parse_tangoio('<td>Avg Wind Speed</td><td>10.2 knots</td><td>27-12-26 18:55:25</td>'
                                  '<td>Avg Wind Direction</td><td>46.1 deg True</td><td>27-12-26 18:55:25</td>')
    assert (tangoio['speed'], tangoio['direction']) == (10.2, 46.1)
    assert tangoio['observed_at'].utcoffset() == timedelta(hours=12)
    assert winds.parse_tangoio('<p>Site offline</p>') is None
    ridge = winds.parse_temata("var gd_speed = [5,10];var gd_direction = [340,350];"
                               "var unt = ['2026/12/27 21:31:42','2026/12/27 21:41:42'];")
    assert round(ridge['speed'], 1) == 5.4 and ridge['direction'] == 350 and ridge['observed_at'].minute == 41


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for f in tests:
        f()
        print('ok ', f.__name__)
    print(f'{len(tests)} passed')
