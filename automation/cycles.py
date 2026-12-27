"""Completed exchange sessions. Cycle labels are not execution dates."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from . import market_calendar as calendar
from .core import InvalidInput

TZ = ZoneInfo('Asia/Taipei')
NY = ZoneInfo('America/New_York')
# Official NYSE early-close sessions; conservative 16:00 for unlisted years.
# https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/default.aspx
EARLY_US = {'2026-11-27', '2026-12-24', '2027-11-26', '2028-07-03', '2028-11-24'}


def instant(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise InvalidInput('SOURCE_TIMESTAMP_REQUIRED')
    return result.astimezone(timezone.utc)


def completed_day(now):
    if now.tzinfo is None:
        raise InvalidInput('TIMEZONE_REQUIRED')
    tw = now.astimezone(TZ).date() - timedelta(days=1)
    ny = now.astimezone(NY)
    us = ny.date() - (timedelta(days=1) if ny.time() < time(16) else timedelta())
    return min(tw, us)


def session(day, tw_check=None, us_check=None):
    opened = {'TW': (tw_check or calendar.is_tw_open)(day), 'US': (us_check or calendar.is_us_open)(day)}
    closes = {}
    if opened['TW']:
        closes['TW'] = datetime.combine(day, time(13, 30), TZ).astimezone(timezone.utc)
    if opened['US']:
        closes['US'] = datetime.combine(day, time(13 if day.isoformat() in EARLY_US else 16), NY).astimezone(timezone.utc)
    return {'date': day.isoformat(), 'open': opened, 'closes': closes,
            'completedAt': max(closes.values()) if closes else None}


def timeline(now, lookup=session, days=32):
    end = completed_day(now)
    return [lookup(end - timedelta(days=i)) for i in range(days)][::-1]
