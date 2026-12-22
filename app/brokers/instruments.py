"""
AngelOne instrument lookup: trading symbol, symbol token and tick size.

AngelOne needs each order to name the instrument exactly ('CROMPTON-EQ' with token
'17094' on NSE), and rejects prices that are not a multiple of the stock's tick size.
Both come from AngelOne's public scrip master (about 40 MB, refreshed daily).

The master is downloaded at most once a day. Only NSE and BSE cash-equity rows are kept,
in a small JSON file that every worker process reads. If today's download fails, the
last saved copy is used (tokens and ticks rarely change); with no copy at all, lookups
raise InstrumentsUnavailable.
"""
import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

import requests

logger = logging.getLogger(__name__)

SCRIP_MASTER_URL = ('https://margincalculator.angelbroking.com/OpenAPI_File/files/'
                    'OpenAPIScripMaster.json')
IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_TICK = 0.05
# NSE equity series, best first. EQ is normal trading; BE is trade-for-trade.
NSE_SERIES = ('EQ', 'BE')


class InstrumentsUnavailable(Exception):
    """The scrip master could not be downloaded and there is no saved copy."""


@dataclass(frozen=True)
class Instrument:
    tradingsymbol: str
    token: str
    tick_size: float   # rupees


def _cache_path() -> str:
    folder = os.environ.get('INSTRUMENTS_CACHE_DIR') or tempfile.gettempdir()
    return os.path.join(folder, 'angelone_equity_instruments.json')


def _today() -> str:
    return datetime.now(IST).date().isoformat()


def _equity_index(rows) -> Dict[str, list]:
    """'NSE:CROMPTON-EQ' -> [tradingsymbol, token, tick in rupees], for cash equities only."""
    index = {}
    for r in rows:
        exch = r.get('exch_seg')
        if exch not in ('NSE', 'BSE') or r.get('instrumenttype') or r.get('expiry'):
            continue
        symbol, token = str(r.get('symbol') or ''), str(r.get('token') or '')
        if not symbol or not token:
            continue
        if exch == 'NSE' and symbol.rsplit('-', 1)[-1] not in NSE_SERIES:
            continue  # bonds, ETFs' other series, indices and so on
        try:
            tick = float(r.get('tick_size') or 0) / 100  # the master gives paise
        except (TypeError, ValueError):
            tick = 0
        index[f'{exch}:{symbol.upper()}'] = [symbol, token, tick if tick > 0 else DEFAULT_TICK]
    return index


def _download() -> Dict[str, list]:
    logger.info("Downloading AngelOne scrip master")
    response = requests.get(SCRIP_MASTER_URL, timeout=120)
    response.raise_for_status()
    index = _equity_index(response.json())
    if len(index) < 1000:  # a real master has several thousand equities
        raise ValueError(f"scrip master looks incomplete: {len(index)} equities")
    return index


def _save(index: Dict[str, list]) -> None:
    path = _cache_path()
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        json.dump({'date': _today(), 'instruments': index}, f)
    os.replace(tmp, path)  # atomic, so other processes never read half a file


def _read_saved() -> Optional[dict]:
    try:
        with open(_cache_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class _Store:
    def __init__(self):
        self._lock = threading.Lock()
        self._index: Dict[str, list] = {}
        self._date = None

    def index(self) -> Dict[str, list]:
        today = _today()
        if self._date == today:
            return self._index
        with self._lock:
            if self._date == today:
                return self._index
            saved = _read_saved()
            if saved and saved.get('date') == today:
                self._index, self._date = saved['instruments'], today
                return self._index
            try:
                index = _download()
                _save(index)
                self._index, self._date = index, today
            except Exception as e:
                if saved and saved.get('instruments'):
                    logger.warning(f"Scrip master download failed ({e}); using the copy "
                                   f"from {saved.get('date')}")
                    # Retry the download on the next call, not on every lookup today
                    self._index, self._date = saved['instruments'], today
                elif self._index:
                    logger.warning(f"Scrip master download failed ({e}); keeping the copy in memory")
                    self._date = today
                else:
                    raise InstrumentsUnavailable(f"AngelOne scrip master unavailable: {e}") from e
            return self._index

    def reset(self):
        """For tests."""
        with self._lock:
            self._index, self._date = {}, None


_store = _Store()


def lookup(symbol: str, exchange: str = 'NSE') -> Optional[Instrument]:
    """
    The AngelOne instrument for a stock, or None if there is no such equity.
    Accepts 'CROMPTON' or 'CROMPTON-EQ' on NSE, and 'CROMPTON' on BSE.
    Raises InstrumentsUnavailable if the scrip master can't be loaded.
    """
    exchange = (exchange or 'NSE').upper()
    symbol = (symbol or '').strip().upper()
    index = _store.index()
    candidates = [symbol]
    if exchange == 'NSE' and symbol.rsplit('-', 1)[-1] not in NSE_SERIES:
        candidates = [f'{symbol}-{series}' for series in NSE_SERIES]
    for name in candidates:
        row = index.get(f'{exchange}:{name}')
        if row:
            return Instrument(*row)
    return None
