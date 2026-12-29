"""Gate updates by each exchange's local trading date, before private Drive access."""
import argparse
import calendar
from datetime import date, datetime, timezone
from functools import lru_cache
from html.parser import HTMLParser
import json
import os
import re
from urllib.error import URLError, HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

TWSE_URL = 'https://www.twse.com.tw/holidaySchedule/holidaySchedule?response=json&date={year}'
NYSE_URL = 'https://www.nyse.com/trade/hours-calendars'


class CalendarUnavailable(ValueError):
    pass


def read_url(url):
    request = Request(url, headers={'User-Agent': 'hamburger-retirement-calendar/1.0'})
    with urlopen(request, timeout=20) as response:
        content = response.read(2_000_001)
    if len(content) > 2_000_000:
        raise CalendarUnavailable('CALENDAR_TOO_LARGE')
    return content


def parse_twse(payload, year):
    if payload.get('stat') != 'ok' or payload.get('queryYear') != year or payload.get('fields', [])[:2] != ['日期', '名稱']:
        raise CalendarUnavailable('TWSE_CALENDAR_YEAR_OR_SCHEMA_MISMATCH')
    rows = payload.get('data', [])
    opened, closed = set(), set()
    for row in rows:
        if not isinstance(row, list) or len(row) < 2:
            raise CalendarUnavailable('TWSE_CALENDAR_ROW_INVALID')
        day = date.fromisoformat(row[0])
        if day.year != year or not isinstance(row[1], str) or not row[1]:
            raise CalendarUnavailable('TWSE_CALENDAR_ROW_INVALID')
        # Opening/resumption and the last pre-Lunar-New-Year session are open.
        # Settlement-only days are closures, even though they mention trading.
        target = opened if ('開始交易日' in row[1] or '最後交易日' in row[1]) else closed
        target.add(day)
    if len(opened) < 2 or len(closed) < 8 or opened & closed:
        raise CalendarUnavailable('TWSE_CALENDAR_INCOMPLETE')
    return opened, closed


class Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.rows, self.row, self.parts = [], [], [], []
        self.depth, self.in_cell, self.sup = 0, False, 0

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            if self.depth == 0:
                self.rows = []
            self.depth += 1
        elif self.depth == 1:
            if tag == 'tr':
                self.row = []
            elif tag in ('td', 'th'):
                self.parts, self.in_cell = [], True
            elif tag == 'sup':
                self.sup += 1
            elif tag == 'br' and self.in_cell:
                self.parts.append(' ')

    def handle_endtag(self, tag):
        if tag == 'table':
            self.depth -= 1
            if self.depth == 0:
                self.tables.append(self.rows)
        elif self.depth == 1:
            if tag in ('td', 'th'):
                self.row.append(' '.join(''.join(self.parts).split()))
                self.in_cell = False
            elif tag == 'tr' and self.row:
                self.rows.append(self.row)
            elif tag == 'sup':
                self.sup = max(0, self.sup - 1)

    def handle_data(self, content):
        if self.depth == 1 and self.in_cell and not self.sup:
            self.parts.append(content)


def parse_nyse(content, year):
    parser = Tables()
    parser.feed(content)
    months = {name: index for index, name in enumerate(calendar.month_name) if name}
    for rows in parser.tables:
        for index, header in enumerate(rows):
            if not header or 'HOLIDAY' not in header[0].upper() or str(year) not in header:
                continue
            column = header.index(str(year))
            closed, count = set(), 0
            for row in rows[index + 1:]:
                if len(row) <= column:
                    raise CalendarUnavailable('NYSE_CALENDAR_ROW_INVALID')
                value = row[column]
                count += 1
                if value.strip() in ('—', '–', '-', ''):
                    continue
                match = re.search(r'(' + '|'.join(months) + r')\s+(\d{1,2})\b', value)
                if not match:
                    raise CalendarUnavailable('NYSE_CALENDAR_DATE_INVALID')
                closed.add(date(year, months[match[1]], int(match[2])))
            if count < 8 or len(closed) < 8:
                raise CalendarUnavailable('NYSE_CALENDAR_INCOMPLETE')
            return closed
    raise CalendarUnavailable('NYSE_CALENDAR_YEAR_NOT_AVAILABLE')


@lru_cache(maxsize=2)
def twse_calendar(year):
    return parse_twse(json.loads(read_url(TWSE_URL.format(year=year))), year)


@lru_cache(maxsize=2)
def nyse_calendar(year):
    try:
        return parse_nyse(read_url(NYSE_URL).decode('utf-8'), year)
    except (CalendarUnavailable, URLError, TimeoutError) as error:
        # The rolling table removes prior years. Fixed official archived bulletin, not guessed holidays.
        if year == 2026:
            import pathlib
            archived = json.loads((pathlib.Path(__file__).parent / 'calendars/nyse-2026.json').read_text())
            reason = f"HTTP_{error.code}" if isinstance(error, HTTPError) else type(error).__name__
            print(f"NYSE_CALENDAR_ARCHIVE year=2026 reason={reason}")
            return {date.fromisoformat(day) for day in archived['closed']}
        raise


def is_tw_open(day):
    if day.weekday() >= 5:
        return False
    opened, closed = twse_calendar(day.year)
    return day in opened or day not in closed


def is_us_open(day):
    if day.weekday() >= 5:
        return False
    # The table contains full closures only. Early-close sessions remain open.
    return day not in nyse_calendar(day.year)


def decide(now, tw_check=is_tw_open, us_check=is_us_open):
    if now.tzinfo is None or now.utcoffset() is None:
        raise CalendarUnavailable('TIMEZONE_REQUIRED')
    from .cycles import completed_day
    completed = completed_day(now)
    days = {'TW': completed, 'US': completed}
    states = {}
    for market, check in (('TW', tw_check), ('US', us_check)):
        try:
            states[market] = bool(check(days[market]))
        except Exception:
            states[market] = None
    if not any(value is True for value in states.values()) and None in states.values():
        raise CalendarUnavailable('MARKET_CALENDAR_UNAVAILABLE')
    return {'dates': {market: day.isoformat() for market, day in days.items()},
            'open': states, 'should_update': any(value is True for value in states.values())}


def emit_output(allowed):
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
            stream.write('should_update=' + str(allowed).lower() + '\n')


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--at', help='Timezone-aware ISO time for deterministic validation')
    parser.add_argument('--manual-force', action='store_true', help='Explicit manual maintenance override')
    args = parser.parse_args(argv)
    try:
        if args.manual_force:
            emit_output(True)
            print('MANUAL_FORCE_UPDATE_ALLOWED')
            return 0
        now = datetime.fromisoformat(args.at.replace('Z', '+00:00')) if args.at else datetime.now(timezone.utc)
        result = decide(now)
        emit_output(result['should_update'])
        print(json.dumps(result, sort_keys=True))
        print('MARKET_UPDATE_ALLOWED' if result['should_update'] else 'BOTH_MARKETS_CLOSED_SKIP')
        return 0
    except Exception:
        emit_output(False)
        print('MARKET_CALENDAR_UNAVAILABLE: previous website retained.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
