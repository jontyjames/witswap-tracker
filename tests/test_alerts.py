"""Phone alerts, run every 5 minutes through a made-up day. Run: python tests/test_alerts.py"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['RUN_SCHEDULER'] = 'false'
os.environ['SUPABASE_URL'] = ''
os.environ['SQLITE_PATH'] = os.path.join(tempfile.mkdtemp(), 'test.db')

import app    # noqa: E402
import config  # noqa: E402

DROPPED, SWUNG = 'The wind has dropped off', 'The wind has swung west'
OCEAN, STINGRAY = 'Potential at Ocean Beach and Waimārama', 'Potential at Stingray Bay'


class Readings:
    """The port's readings every 5 minutes, showing only what had arrived by the pretend time."""
    name = 'test'

    def __init__(self, wind, swell):
        self.wind, self.swell, self.now, self.state = wind, swell, None, {}

    def _times(self, since, minutes):
        t = since.replace(minute=0, second=0, microsecond=0)
        while t <= self.now:
            if t >= since:
                yield t
            t += timedelta(minutes=minutes)

    def station_since(self, since):
        return [{'observed_at': app.iso_utc(t), **dict(zip(('clarke_speed', 'clarke_direction'), self.wind(t)))}
                for t in self._times(since, 5)]

    def buoys_since(self, since):
        return [{'buoy_id': config.PRIMARY_BUOY, 'observed_at': app.iso_utc(t),
                 **dict(zip(('wave_height', 'peak_period', 'wave_direction'), self.swell))}
                for t in self._times(since, 30)]

    def get_spot_state(self, spot):
        return self.state.get(spot)

    def set_spot_state(self, spot, status, since, last_alert_at):
        self.state[spot] = {'status': status, 'since': since, 'last_alert_at': last_alert_at}


def buzzes(steps, swell=(0.7, 11, 95), start=10, end=21, **patches):
    """[(time, title, message)] sent on 28 Dec (last light about 8:55pm).
    steps: [(hour from, knots, direction)], e.g. 17.5 is 5:30pm."""
    def wind(t):
        h = t.hour + t.minute / 60 if t.day == 28 else 0
        return [(speed, deg) for frm, speed, deg in steps if h >= frm or frm == steps[0][0]][-1]

    store, sent = Readings(wind, swell), []
    fc = {'swell_height': swell[0], 'swell_period': swell[1] / config.FORECAST_PERIOD_FACTOR, 'swell_direction': swell[2]}
    with mock.patch.multiple(app, store=store, now_nz=lambda: store.now, forecast_now=lambda t, point='bay': fc,
                             **{'current_forecast': lambda point='bay': [fc], **patches}), \
            mock.patch.object(app.alerts, 'send', lambda title, message, **k: sent.append(
                (store.now.strftime('%H:%M'), title, message)) or True):
        store.now = datetime(2026, 12, 28, int(start), int(start % 1 * 60), tzinfo=app.NZ_TZ)
        stop = store.now.replace(hour=0, minute=0) + timedelta(hours=end)
        while store.now < stop:
            app.check_alerts()
            store.now += timedelta(minutes=5)
    return sent


def titles(sent):
    return [title for _, title, _ in sent]


def test_a_sea_breeze_dying_with_swell_buzzes_once():
    sent = buzzes([(0, 14, 90), (17, 4, 90)])
    assert titles(sent) == [DROPPED], sent
    when, _, message = sent[0]
    assert '17:10' <= when <= '17:40'
    assert message.startswith("It was east 90°, 14 knots at 4pm, now east 90°, 4 knots. That's at the port.")
    assert 'Ocean Beach and Waimārama: potential. About 1.2 m on the beach from the east, 11 seconds apart.' in message
    assert 'Awatoto' not in message                                    # 0.7 m is too small there


def test_wind_swinging_round_to_the_west_buzzes():
    sent = buzzes([(0, 14, 90), (14, 14, 280)], end=18)
    assert titles(sent) == [SWUNG], sent
    assert sent[0][2].startswith("It was east 90°, 14 knots at 1pm, now west 280°, 14 knots. That's at the port.")


def test_a_maybe_is_worth_a_buzz_but_a_small_day_is_not():
    drop = [(0, 14, 90), (17, 4, 90)]
    sent = buzzes(drop, swell=(0.42, 11, 95))                          # 0.8 m on the beach, needs 0.85
    assert titles(sent) == [DROPPED] and 'Ocean Beach and Waimārama: maybe (too small).' in sent[0][2]
    assert buzzes(drop, swell=(0.3, 11, 95)) == []
    assert buzzes(drop, swell=(0.9, 4, 95)) == []                      # chop


def test_a_small_swell_with_a_long_gap_counts_for_more_than_the_same_size_of_short_swell():
    """0.4 m at the buoy was a good day out at Waimārama on 29 and 30 Dec 2026, because it was groundswell."""
    assert titles(buzzes([(0, 4, 90)], swell=(0.4, 14, 95), end=12)) == [OCEAN]
    assert buzzes([(0, 4, 90)], swell=(0.4, 8, 95), end=12) == []


def test_quiet_when_nothing_changes_or_it_is_nearly_dark():
    assert buzzes([(0, 14, 90)]) == []
    assert DROPPED not in titles(buzzes([(0, 4, 90)]))
    assert DROPPED not in titles(buzzes([(0, 14, 90), (20, 3, 90)]))   # an hour before last light
    assert buzzes([(0, 14, 90), (3, 4, 90)], start=2, end=5.9) == []   # before 6am
    assert buzzes([(0, 4, 90)], start=20.1) == []                      # comes good with no time left to surf it


def test_a_beach_that_has_just_buzzed_is_not_named_again():
    """10 knots easing to 7 turns the beach on. Easing to 4 later is the same good spell."""
    assert titles(buzzes([(0, 10, 90), (16, 7, 90), (17, 4, 90)])) == [OCEAN]


def test_a_second_go_the_same_day_still_buzzes():
    """On at 10am, blown out at 11, glassed off at 2pm: too soon for the beach's own alert to repeat."""
    sent = buzzes([(0, 4, 90), (11, 14, 90), (14, 4, 90)], end=18)
    assert titles(sent) == [OCEAN, DROPPED], sent
    assert '14:10' <= sent[1][0] <= '14:40'


def test_wind_that_keeps_flicking_does_not_keep_buzzing():
    steps = [(0, 14, 90)] + [(12 + n / 2, 4 if n % 2 == 0 else 14, 90) for n in range(12)]
    assert titles(buzzes(steps, end=18)).count(DROPPED) <= 2


def test_one_long_good_spell_is_one_buzz():
    """On all day: say so once, not every few hours."""
    assert titles(buzzes([(0, 4, 90)], start=6)) == [OCEAN]


def test_the_morning_message_covers_the_beach_that_is_already_on():
    """A beach on at 6am is in the morning message, so its own alert keeps quiet. An hour here and there
    isn't worth a message at all."""
    six = datetime(2026, 12, 28, 6, 0, tzinfo=app.NZ_TZ)

    def morning(good_until):
        hours = [{'valid_time': six + timedelta(hours=n), 'swell_height': 0.7, 'swell_period': 11 / config.FORECAST_PERIOD_FACTOR,
                  'swell_direction': 95, 'wind_speed': 4 if 6 + n < good_until else 16, 'wind_direction': 90} for n in range(16)]
        store, sent = Readings(lambda t: (4, 90), (0.7, 11, 95)), []
        with mock.patch.multiple(app, store=store, now_nz=lambda: store.now, current_forecast=lambda point='bay': hours,
                                 forecast_now=lambda t, point='bay': hours[0]), \
                mock.patch.object(app.alerts, 'send', lambda title, message, **k: sent.append((title, message)) or True):
            store.now = six - timedelta(minutes=5)
            app.check_alerts()
            store.now = six
            app.morning_digest()
            for _ in range(24):
                store.now += timedelta(minutes=5)
                app.check_alerts()
        return sent

    sent = morning(good_until=12)
    assert len(sent) == 1 and sent[0][0] == 'Surf potential today', sent
    assert sent[0][1].startswith('Ocean Beach and Waimārama, 6am–12pm: About 1.2 m on the beach from the east'), sent
    assert [title for title, _ in morning(good_until=7)] == [OCEAN]    # no morning message, so it gets its own


def test_a_beach_the_wind_alert_does_not_name_keeps_its_own():
    """Stingray Bay doesn't care about wind. Its tide comes right at 7:17am, minutes before the wind alert."""
    sent = buzzes([(0, 14, 90), (7.08, 4, 90)], swell=(1.3, 13, 95), start=6, end=9)
    assert titles(sent) == [DROPPED, STINGRAY], sent
    assert 'Stingray' not in sent[0][2] and sent[1][0] == '07:30'


def test_a_fault_in_the_wind_check_does_not_stop_the_beach_alerts():
    def broken(*_):
        raise RuntimeError('broken')
    with mock.patch.object(app.logger, 'warning') as logged:
        assert titles(buzzes([(0, 14, 90), (17, 4, 90)], check_wind=broken)) == [OCEAN]
    assert logged.called


def test_no_forecast_means_no_new_call_on_the_open_coast():
    """Its last call stays put until the forecast is back, instead of dropping to 'not likely'."""
    sent = buzzes([(0, 4, 90)], start=10, end=11, current_forecast=lambda point='bay': [])
    assert sent == []


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for f in tests:
        f()
        print('ok ', f.__name__)
    print(f'{len(tests)} passed')
