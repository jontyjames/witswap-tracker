"""Sunrise and sunset at Napier, from the standard sunrise equation (good to a minute or two)."""
import math
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

NZ_TZ = ZoneInfo('Pacific/Auckland')
LAT, LON = -39.55, 176.95
J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)


@lru_cache(maxsize=64)
def times(date):
    """(sunrise, sunset) for a date in New Zealand."""
    noon = datetime(date.year, date.month, date.day, 12, tzinfo=NZ_TZ)
    n = round((noon - J2000).total_seconds() / 86400 + LON / 360) - LON / 360
    anomaly = math.radians((357.5291 + 0.98560028 * n) % 360)
    centre = 1.9148 * math.sin(anomaly) + 0.02 * math.sin(2 * anomaly)
    ecliptic = anomaly + math.radians(centre + 180 + 102.9372)
    transit = n + 0.0053 * math.sin(anomaly) - 0.0069 * math.sin(2 * ecliptic)
    tilt = math.asin(math.sin(ecliptic) * math.sin(math.radians(23.44)))
    lat = math.radians(LAT)
    half_day = math.degrees(math.acos((math.sin(math.radians(-0.833)) - math.sin(lat) * math.sin(tilt))
                                      / (math.cos(lat) * math.cos(tilt)))) / 360
    return tuple((J2000 + timedelta(days=transit + d)).astimezone(NZ_TZ) for d in (-half_day, half_day))
