"""Swell-picking and spot-rule tests. Run: python -m pytest tests  (or: python tests/test_swell.py)"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['RUN_SCHEDULER'] = 'false'
os.environ['SUPABASE_URL'] = ''
os.environ['SQLITE_PATH'] = os.path.join(tempfile.mkdtemp(), 'test.db')

import app    # noqa: E402
import config  # noqa: E402
import rules  # noqa: E402

NZ = ZoneInfo('Pacific/Auckland')
AWATOTO = next(s for s in config.SPOTS if s['id'] == 'awatoto')
WAIMARAMA = next(s for s in config.SPOTS if s['id'] == 'waimarama')
T = datetime(2026, 12, 10, 15, 0, tzinfo=NZ)   # incoming tide (low 13:37, high 19:40)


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
            'wind_speed': wind[0], 'wind_direction': wind[1]}


def conditions(sw, wind_speed, wind_dir):
    return {'height': sw['height'], 'period': sw['period'], 'direction': sw['direction'],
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


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for f in tests:
        f()
        print('ok ', f.__name__)
    print(f'{len(tests)} passed')
