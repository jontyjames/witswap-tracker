"""Napier tide predictions from LINZ (official tables, saved in data/linz_napier_YYYY.csv).

Refresh each year from:
https://static.charts.linz.govt.nz/tide-tables/maj-ports/csv/Napier%20YYYY.csv
"""
import csv
import glob
import math
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

NZ_TZ = ZoneInfo('Pacific/Auckland')
_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
_EVENTS = None


def _load():
    events = []
    for path in sorted(glob.glob(os.path.join(_DIR, 'linz_napier_*.csv'))):
        with open(path, encoding='utf-8-sig') as f:
            for row in csv.reader(f):
                if len(row) < 6 or not row[0].strip().isdigit():
                    continue
                day, month, year = int(row[0]), int(row[2]), int(row[3])
                for i in range(4, len(row) - 1, 2):
                    t, h = row[i].strip(), row[i + 1].strip()
                    if not t or not h:
                        continue
                    hh, mm = map(int, t.split(':'))
                    events.append([datetime(year, month, day, hh, mm, tzinfo=NZ_TZ), float(h)])
    events.sort(key=lambda e: e[0])
    for i, e in enumerate(events):  # mark high/low by comparing neighbours
        nb = events[i + 1][1] if i + 1 < len(events) else events[i - 1][1]
        e.append('high' if e[1] > nb else 'low')
    return events


def events():
    global _EVENTS
    if _EVENTS is None:
        _EVENTS = _load()
    return _EVENTS


def _bracket(t):
    ev = events()
    for i in range(len(ev) - 1):
        if ev[i][0] <= t < ev[i + 1][0]:
            return ev[i], ev[i + 1]
    return None, None


def height_at(t):
    a, b = _bracket(t)
    if not a:
        return None
    frac = (t - a[0]) / (b[0] - a[0])
    return a[1] + (b[1] - a[1]) * (1 - math.cos(math.pi * frac)) / 2


def state_at(t):
    """{'rising': bool, 'prev': event, 'next': event, 'hours_to_high': float, ...}"""
    a, b = _bracket(t)
    if not a:
        return None
    ev = events()
    nearest_high = min((e for e in ev if e[2] == 'high' and abs((e[0] - t).total_seconds()) < 86400),
                       key=lambda e: abs((e[0] - t).total_seconds()), default=None)
    return {
        'rising': a[2] == 'low',
        'prev': {'time': a[0].isoformat(), 'height': a[1], 'type': a[2]},
        'next': {'time': b[0].isoformat(), 'height': b[1], 'type': b[2]},
        'hours_from_high': ((t - nearest_high[0]).total_seconds() / 3600) if nearest_high else None,
        'height': round(height_at(t), 2),
    }


def curve(start, end, step_minutes=15):
    out, t = [], start
    while t <= end:
        h = height_at(t)
        if h is not None:
            out.append({'t': t.isoformat(), 'h': round(h, 2)})
        t += timedelta(minutes=step_minutes)
    return out


def events_between(start, end):
    return [{'time': e[0].isoformat(), 'height': e[1], 'type': e[2]}
            for e in events() if start <= e[0] <= end]
