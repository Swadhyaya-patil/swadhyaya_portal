"""AngelOne scrip-master lookup and tick rounding. Run with: python -m unittest discover tests"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from app.brokers import instruments
from app.brokers.instruments import Instrument, InstrumentsUnavailable
from app.services.trade_engine import floor_to_tick

# Rows as AngelOne publishes them: every value a string, tick_size in paise
RAW = [
    {'token': '17094', 'symbol': 'CROMPTON-EQ', 'name': 'CROMPTON', 'expiry': '', 'instrumenttype': '',
     'exch_seg': 'NSE', 'tick_size': '1.000000'},
    {'token': '539876', 'symbol': 'CROMPTON', 'name': 'CROMPTON', 'expiry': '', 'instrumenttype': '',
     'exch_seg': 'BSE', 'tick_size': '5.000000'},
    {'token': '2181', 'symbol': 'BOSCHLTD-EQ', 'name': 'BOSCHLTD', 'expiry': '', 'instrumenttype': '',
     'exch_seg': 'NSE', 'tick_size': '500.000000'},
    {'token': '16669', 'symbol': 'BAJAJ-AUTO-EQ', 'name': 'BAJAJ-AUTO', 'expiry': '', 'instrumenttype': '',
     'exch_seg': 'NSE', 'tick_size': '10.000000'},
    {'token': '999', 'symbol': 'TTONLY-BE', 'name': 'TTONLY', 'expiry': '', 'instrumenttype': '',
     'exch_seg': 'NSE', 'tick_size': '1.000000'},
    {'token': '888', 'symbol': 'SOMEBOND-N1', 'name': 'SOMEBOND', 'expiry': '', 'instrumenttype': '',
     'exch_seg': 'NSE', 'tick_size': '1.000000'},
    {'token': '35003', 'symbol': 'CROMPTON30DEC26FUT', 'name': 'CROMPTON', 'expiry': '30DEC2026',
     'instrumenttype': 'FUTSTK', 'exch_seg': 'NFO', 'tick_size': '5.000000'},
    {'token': '99926000', 'symbol': 'Nifty 50', 'name': 'NIFTY', 'expiry': '', 'instrumenttype': 'AMXIDX',
     'exch_seg': 'NSE', 'tick_size': '0.000000'},
]


class EquityIndexTest(unittest.TestCase):
    def test_keeps_cash_equities_with_ticks_in_rupees(self):
        index = instruments._equity_index(RAW)
        self.assertEqual(index['NSE:CROMPTON-EQ'], ['CROMPTON-EQ', '17094', 0.01])
        self.assertEqual(index['BSE:CROMPTON'], ['CROMPTON', '539876', 0.05])
        self.assertEqual(index['NSE:BOSCHLTD-EQ'][2], 5.0)
        self.assertIn('NSE:TTONLY-BE', index)
        self.assertEqual(len(index), 5)  # no bond series, future or index

    def test_floor_to_tick(self):
        self.assertEqual(floor_to_tick(219.7, 0.01), 219.7)
        self.assertEqual(floor_to_tick(217.503, 0.05), 217.5)
        self.assertEqual(floor_to_tick(1401.83, 0.1), 1401.8)
        self.assertEqual(floor_to_tick(64419.23, 5), 64415)
        self.assertEqual(floor_to_tick(114.95, 0.05), 114.95)


class LookupTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        env = patch.dict(os.environ, {'INSTRUMENTS_CACHE_DIR': self.dir.name})
        env.start()
        self.addCleanup(env.stop)
        instruments._store.reset()
        self.addCleanup(instruments._store.reset)
        self.downloads = 0
        self.fail = False

        def download():
            self.downloads += 1
            if self.fail:
                raise ConnectionError('offline')
            return instruments._equity_index(RAW)
        dl = patch.object(instruments, '_download', download)
        dl.start()
        self.addCleanup(dl.stop)

    def test_lookup(self):
        self.assertEqual(instruments.lookup('CROMPTON'), Instrument('CROMPTON-EQ', '17094', 0.01))
        self.assertEqual(instruments.lookup('crompton-eq', 'nse').token, '17094')
        self.assertEqual(instruments.lookup('CROMPTON', 'BSE'), Instrument('CROMPTON', '539876', 0.05))
        self.assertEqual(instruments.lookup('BAJAJ-AUTO').tradingsymbol, 'BAJAJ-AUTO-EQ')
        self.assertEqual(instruments.lookup('TTONLY').tradingsymbol, 'TTONLY-BE')
        self.assertIsNone(instruments.lookup('NOSUCH'))
        self.assertIsNone(instruments.lookup('SOMEBOND'))

    def test_downloads_once_a_day_shared_through_the_file(self):
        instruments.lookup('CROMPTON')
        instruments._store.reset()  # another worker process
        instruments.lookup('BOSCHLTD')
        self.assertEqual(self.downloads, 1)

    def test_old_copy_used_when_download_fails(self):
        path = instruments._cache_path()
        with open(path, 'w') as f:
            json.dump({'date': '2026-01-01', 'instruments': instruments._equity_index(RAW)}, f)
        self.fail = True
        self.assertEqual(instruments.lookup('CROMPTON').token, '17094')
        instruments.lookup('BOSCHLTD')
        self.assertEqual(self.downloads, 1)  # not retried on every lookup

    def test_no_copy_and_no_download(self):
        self.fail = True
        with self.assertRaises(InstrumentsUnavailable):
            instruments.lookup('CROMPTON')


if __name__ == '__main__':
    unittest.main()
