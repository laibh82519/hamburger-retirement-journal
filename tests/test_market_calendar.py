import contextlib
from datetime import date, datetime
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from automation import market_calendar as market


def tw_fixture(year=2026):
    return {'stat': 'ok', 'queryYear': year, 'fields': ['日期', '名稱', '說明'], 'data': [
        [f'{year}-01-02', '國曆新年開始交易日', ''],
        [f'{year}-02-11', '農曆春節前最後交易日', ''],
        [f'{year}-02-23', '農曆春節後開始交易日', ''],
        [f'{year}-02-12', '市場無交易，僅辦理結算交割作業', ''],
        [f'{year}-02-13', '市場無交易，僅辦理結算交割作業', ''],
        *[[f'{year}-{day}', '休市', ''] for day in ('01-01', '02-16', '02-17', '02-18', '02-19', '02-20', '12-25')],
    ]}


NYSE_FIXTURE = '''<table><tr><th>Holiday<sup>1</sup></th><th>2026</th><th>2027</th></tr>
<tr><td>New Year</td><td>Thursday, January 1</td><td>Friday, January 1</td></tr>
<tr><td>MLK</td><td>Monday, January 19</td><td>Monday, January 18</td></tr>
<tr><td>Washington</td><td>Monday, February 16</td><td>Monday, February 15</td></tr>
<tr><td>Good Friday</td><td>Friday, April 3</td><td>Friday, March 26</td></tr>
<tr><td>Memorial</td><td>Monday, May 25</td><td>Monday, May 31</td></tr>
<tr><td>Juneteenth</td><td>Friday, June 19</td><td>Friday, June 18</td></tr>
<tr><td>Independence</td><td>Friday, July 3 (observed)</td><td>Monday, July 5</td></tr>
<tr><td>Labor</td><td>Monday, September 7</td><td>Monday, September 6</td></tr>
<tr><td>Thanksgiving</td><td>Thursday, November 26</td><td>Thursday, November 25</td></tr>
<tr><td>Christmas</td><td>Friday, December 25<sup>7</sup></td><td>Friday, December 24</td></tr></table>
<p>Early close: November 27 and December 24, 2026.</p>'''


class CalendarTests(unittest.TestCase):
    def test_tw_settlement_only_is_closed_but_first_and_last_sessions_are_open(self):
        opened, closed = market.parse_twse(tw_fixture(), 2026)
        self.assertIn(date(2026, 2, 12), closed)
        self.assertIn(date(2026, 2, 13), closed)
        self.assertIn(date(2026, 2, 11), opened)
        self.assertIn(date(2026, 2, 23), opened)
        with patch.object(market, 'twse_calendar', return_value=(opened, closed)):
            self.assertFalse(market.is_tw_open(date(2026, 2, 12)))
            self.assertTrue(market.is_tw_open(date(2026, 2, 11)))

    def test_wrong_year_incomplete_and_conflicting_tw_calendars_are_refused(self):
        with self.assertRaises(market.CalendarUnavailable): market.parse_twse(tw_fixture(2027), 2026)
        with self.assertRaises(market.CalendarUnavailable): market.parse_twse({'stat': 'ok'}, 2026)
        fixture = tw_fixture()
        fixture['data'].append(['2026-01-02', '休市', ''])
        with self.assertRaises(market.CalendarUnavailable): market.parse_twse(fixture, 2026)

    def test_nyse_observed_holidays_footnotes_and_early_closes(self):
        closed = market.parse_nyse(NYSE_FIXTURE, 2026)
        self.assertIn(date(2026, 7, 3), closed)
        self.assertIn(date(2026, 12, 25), closed)
        with patch.object(market, 'nyse_calendar', return_value=closed):
            self.assertTrue(market.is_us_open(date(2026, 11, 27)))
            self.assertTrue(market.is_us_open(date(2026, 12, 24)))
            self.assertFalse(market.is_us_open(date(2026, 12, 25)))

    def test_nyse_wrong_year_and_invalid_html_never_mean_open(self):
        for content, year in ((NYSE_FIXTURE, 2029), ('<html>service unavailable</html>', 2026)):
            with self.assertRaises(market.CalendarUnavailable): market.parse_nyse(content, year)

    def test_nyse_network_error_uses_only_matching_archive(self):
        market.nyse_calendar.cache_clear()
        self.addCleanup(market.nyse_calendar.cache_clear)
        with patch.object(market, 'read_url', side_effect=market.HTTPError('', 503, '', {}, None)):
            self.assertFalse(market.is_us_open(date(2026, 12, 25)))
            self.assertTrue(market.is_us_open(date(2026, 12, 29)))
            with self.assertRaises(market.HTTPError):
                market.nyse_calendar(2027)

    def test_weekends_do_not_need_network(self):
        with patch.object(market, 'read_url', side_effect=AssertionError('network not expected')):
            self.assertFalse(market.is_tw_open(date(2026, 12, 26)))
            self.assertFalse(market.is_us_open(date(2026, 12, 26)))

    def test_saturday_taipei_uses_friday_new_york_in_winter_and_summer(self):
        for instant, tw, us in (('2026-12-18T22:00:00+00:00', '2026-12-18', '2026-12-18'),
                                ('2026-07-10T22:00:00+00:00', '2026-07-10', '2026-07-10')):
            seen = {}
            def check_tw(day): seen['TW'] = day.isoformat(); return False
            def check_us(day): seen['US'] = day.isoformat(); return True
            decision = market.decide(datetime.fromisoformat(instant), check_tw, check_us)
            self.assertEqual(seen, {'TW': tw, 'US': us})
            self.assertTrue(decision['should_update'])

    def test_either_market_open_allows_update_both_closed_skips(self):
        instant = datetime.fromisoformat('2026-12-19T22:00:00+00:00')
        for tw, us in ((False, False), (True, False), (False, True), (True, True)):
            self.assertEqual(market.decide(instant, lambda d: tw, lambda d: us)['should_update'], tw or us)

    def test_unknown_is_not_silently_treated_as_closed(self):
        instant = datetime.fromisoformat('2026-12-19T22:00:00+00:00')
        def unavailable(day): raise OSError()
        with self.assertRaises(market.CalendarUnavailable): market.decide(instant, lambda d: False, unavailable)
        self.assertTrue(market.decide(instant, lambda d: True, unavailable)['should_update'])

    def test_cross_year_local_dates_and_naive_time(self):
        instant = datetime.fromisoformat('2026-12-31T22:00:00+00:00')
        result = market.decide(instant, lambda d: False, lambda d: True)
        self.assertEqual(result['dates'], {'TW': '2026-12-31', 'US': '2026-12-31'})
        with self.assertRaises(market.CalendarUnavailable): market.decide(datetime(2026, 12, 26))

    def test_closed_gate_emits_skip_without_updating_any_website_files(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'output'
            with patch.dict(os.environ, {'GITHUB_OUTPUT': str(output)}), patch.object(market, 'decide', return_value={'should_update': False}), contextlib.redirect_stdout(io.StringIO()) as captured:
                self.assertEqual(market.main(['--at', '2026-12-19T22:00:00Z']), 0)
            self.assertEqual(output.read_text(), 'should_update=false\n')
            self.assertIn('BOTH_MARKETS_CLOSED_SKIP', captured.getvalue())
            self.assertEqual(len(list(Path(temp).iterdir())), 1)

    def test_explicit_manual_maintenance_override_does_not_depend_on_calendar(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'output'
            with patch.dict(os.environ, {'GITHUB_OUTPUT': str(output)}), patch.object(market, 'decide', side_effect=AssertionError()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(market.main(['--manual-force']), 0)
            self.assertEqual(output.read_text(), 'should_update=true\n')

    def test_calendar_failure_emits_no_update_and_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'output'
            with patch.dict(os.environ, {'GITHUB_OUTPUT': str(output)}), patch.object(market, 'decide', side_effect=OSError()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(market.main([]), 1)
            self.assertEqual(output.read_text(), 'should_update=false\n')

    def test_workflow_guards_drive_ocr_and_heartbeat_before_private_access(self):
        workflow = (Path(__file__).parents[1] / '.github/workflows/daily-update.yml').read_text()
        self.assertLess(workflow.index('id: market'), workflow.index('name: Install OCR tools'))
        for name in ('Install OCR tools', 'Read private inputs and stage validated public output', 'Maintain a date-only repository heartbeat every 28 days'):
            self.assertIn('- name: ' + name + "\n        if: steps.market.outputs.should_update == 'true'", workflow)
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.acceptance", workflow)
        self.assertIn("python3 -m automation.run preflight", workflow)
        self.assertIn("cron: '0,30 22 * * *'", workflow)


if __name__ == '__main__': unittest.main()
