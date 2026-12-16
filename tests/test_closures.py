"""Network-free tests for market-closure detection.

Regression: yfinance returns an empty (NaN) bar for the current day after hours, which
save_quotes skips. The date then looked "missing" for QQQ/CSCO and was recorded as a market
closure although the market was open (2026-09-03, 09-04, 09-23, 11-04 in the live DB).

Run from the project folder:   python -m unittest discover -s tests -v
"""
import logging
import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import stock_system as ss  # noqa: E402

logging.disable(logging.CRITICAL)  # importing the module opens the real log; keep tests out of it

def d(s):
    return datetime.strptime(s, '%Y-%m-%d').date()


class ClosureTests(unittest.TestCase):
    """2026-11-02 is a Monday; 11-04 a Wednesday; 11-07 a Saturday."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = ss.DB_PATH
        ss.DB_PATH = os.path.join(self._tmp.name, 'test.db')
        ss.setup_database()
        ss.initialize_default_config()

    def tearDown(self):
        ss.DB_PATH = self._old_db
        self._tmp.cleanup()

    def _store(self, symbol, *dates):
        conn = ss.get_db_connection()
        conn.execute("INSERT OR IGNORE INTO symbols (symbol, active) VALUES (?, 1)", (symbol,))
        for dt in dates:
            conn.execute("INSERT INTO daily_quotes (symbol, quote_date, close, volume) VALUES (?, ?, 10, 1)",
                         (symbol, dt))
        conn.commit()
        conn.close()

    def _closed(self):
        return [c['date'] for c in ss.get_market_closures()]

    # --- detect_market_closures ------------------------------------------------------

    def test_gap_before_newest_quote_is_a_closure(self):
        self._store('QQQ', '2026-11-02', '2026-11-04')
        ss.detect_market_closures('QQQ', ['2026-11-03'])
        self.assertEqual(self._closed(), ['2026-11-03'])

    def test_gap_after_newest_quote_is_not_a_closure(self):
        self._store('QQQ', '2026-11-02', '2026-11-03')
        ss.detect_market_closures('QQQ', ['2026-11-04'])
        self.assertEqual(self._closed(), [])

    def test_no_stored_quotes_is_not_a_closure(self):
        ss.detect_market_closures('QQQ', ['2026-11-04'])  # no rows at all
        self.assertEqual(self._closed(), [])

    def test_non_reference_symbol_never_marks(self):
        self._store('AAA', '2026-11-02', '2026-11-04')
        ss.detect_market_closures('AAA', ['2026-11-03'])
        self.assertEqual(self._closed(), [])

    def test_weekend_gap_is_skipped(self):
        self._store('QQQ', '2026-11-06', '2026-11-09')
        ss.detect_market_closures('QQQ', ['2026-11-07'])
        self.assertEqual(self._closed(), [])

    # --- get_missing_dates -----------------------------------------------------------

    def test_missing_dates_skips_known_closures(self):
        """get_market_closures returns dicts; the old `date in list_of_dicts` never matched."""
        self._store('QQQ', '2026-11-02', '2026-11-05')
        self.assertEqual(ss.get_missing_dates('QQQ', d('2026-11-02'), d('2026-11-05')),
                         ['2026-11-03', '2026-11-04'])
        ss.mark_market_closure('2026-11-04', 'Test holiday')
        self.assertEqual(ss.get_missing_dates('QQQ', d('2026-11-02'), d('2026-11-05')), ['2026-11-03'])

    def test_known_closure_is_not_remarked_by_an_update(self):
        self._store('QQQ', '2026-11-02', '2026-11-03')
        ss.mark_market_closure('2026-11-04', 'Test holiday')
        good_bar = [{'symbol': 'QQQ', 'quote_date': '2026-11-05', 'open': 1.0, 'high': 1.0,
                     'low': 1.0, 'close': 1.0, 'volume': 1000, 'data_source': 'yfinance'}]
        with mock.patch.object(ss, '_fetch_end_date', return_value=d('2026-11-05')), \
                mock.patch.object(ss, 'fetch_data_multi_source', return_value=good_bar), \
                mock.patch.object(ss, 'mark_market_closure') as mark:
            ss.smart_update_symbol('QQQ')
        mark.assert_not_called()

    # --- closure reasons -------------------------------------------------------------

    def _reason(self, date):
        return {c['date']: c['reason'] for c in ss.get_market_closures()}[date]

    def test_remarking_without_reason_keeps_existing_reason(self):
        """What blanked Jul 3, Sep 7 and Nov 26 in the live DB: re-detection used to REPLACE the row."""
        ss.mark_market_closure('2026-11-26', 'Thanksgiving Day')
        ss.mark_market_closure('2026-11-26')
        ss.mark_market_closure('2026-11-26', '')
        self.assertEqual(self._reason('2026-11-26'), 'Thanksgiving Day')

    def test_remarking_with_a_reason_replaces_it(self):
        ss.mark_market_closure('2026-11-26')
        ss.mark_market_closure('2026-11-26', 'Thanksgiving Day')
        self.assertEqual(self._reason('2026-11-26'), 'Thanksgiving Day')

    def test_detected_closure_gets_its_builtin_reason(self):
        self._store('QQQ', '2026-11-25', '2026-11-27')
        ss.detect_market_closures('QQQ', ['2026-11-26'])
        self.assertEqual(self._reason('2026-11-26'), 'Thanksgiving Day')

    def test_detected_closure_not_in_builtin_list_has_no_reason(self):
        self._store('QQQ', '2026-11-02', '2026-11-04')
        ss.detect_market_closures('QQQ', ['2026-11-03'])
        self.assertEqual(self._reason('2026-11-03'), '')

    def test_builtin_reasons(self):
        self.assertEqual(ss.builtin_closure_reason('2026-07-03'), 'Independence Day')
        self.assertEqual(ss.builtin_closure_reason('2026-09-07'), 'Labor Day')
        self.assertEqual(ss.builtin_closure_reason('2021-12-24'), 'Christmas')
        self.assertEqual(ss.builtin_closure_reason('2022-01-17'), 'Birthday of Martin Luther King, Jr')
        self.assertEqual(ss.builtin_closure_reason('2026-12-24'), 'Christmas (early close 09:30-13:00)')
        self.assertIsNone(ss.builtin_closure_reason('2026-11-03'))

    def test_builtin_closures_are_weekdays_with_unique_dates(self):
        entries = ss.MARKET_CLOSURES + ss.MARKET_CLOSURES_PRE_2023
        dates = [e['atDate'] for e in entries]
        self.assertEqual(len(dates), len(set(dates)))
        for dt in dates:
            self.assertLess(datetime.strptime(dt, '%Y-%m-%d').weekday(), 5, dt)

    def test_seeding_includes_pre_2023_entries_with_reasons(self):
        with mock.patch('builtins.print'):
            ss.import_closures_from_builtin()
        self.assertEqual(len(ss.get_market_closures()), len(ss.MARKET_CLOSURES + ss.MARKET_CLOSURES_PRE_2023))
        self.assertEqual(self._reason('2021-07-05'), 'Independence Day')
        self.assertTrue(all(c['reason'] for c in ss.get_market_closures()))

    # --- end to end through smart_update_symbol --------------------------------------

    def test_nan_bar_for_today_does_not_mark_closure(self):
        """The real failure: today's bar comes back NaN, nothing is saved for it."""
        self._store('QQQ', '2026-11-02', '2026-11-03')
        nan_bar = [{'symbol': 'QQQ', 'quote_date': '2026-11-04', 'open': None, 'high': None,
                    'low': None, 'close': None, 'volume': 1000, 'data_source': 'yfinance'}]
        with mock.patch.object(ss, '_fetch_end_date', return_value=d('2026-11-04')), \
                mock.patch.object(ss, 'fetch_data_multi_source', return_value=nan_bar):
            ss.smart_update_symbol('QQQ')
        self.assertEqual(self._closed(), [])
        self.assertEqual(ss.get_last_date_for_symbol('QQQ'), d('2026-11-03'))  # still retried next run

    def test_real_holiday_is_marked_once_a_later_day_has_data(self):
        """Wed 11-04 genuinely shut: caught on the update that brings in Thu 11-05."""
        self._store('QQQ', '2026-11-02', '2026-11-03')
        good_bar = [{'symbol': 'QQQ', 'quote_date': '2026-11-05', 'open': 1.0, 'high': 1.0,
                     'low': 1.0, 'close': 1.0, 'volume': 1000, 'data_source': 'yfinance'}]
        with mock.patch.object(ss, '_fetch_end_date', return_value=d('2026-11-05')), \
                mock.patch.object(ss, 'fetch_data_multi_source', return_value=good_bar):
            ss.smart_update_symbol('QQQ')
        self.assertEqual(self._closed(), ['2026-11-04'])


if __name__ == '__main__':
    unittest.main()
