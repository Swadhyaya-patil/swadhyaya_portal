"""Recommendation validation shared by the admin form and the JSON API."""
from datetime import datetime
import math

from app.models import RiskCategory

MAX_PRICE = 1_000_000_000


def parse_recommendation(data):
    """Validate a form or JSON mapping and return Recommendation column values.

    Raises ValueError with a readable message.
    """
    symbol = str(data.get('symbol') or '').upper().strip()
    if not symbol or len(symbol) > 50:
        raise ValueError('Symbol is required (50 characters at most).')
    exchange = str(data.get('exchange') or 'NSE').upper().strip()
    if exchange not in ('NSE', 'BSE'):
        raise ValueError('Exchange must be NSE or BSE.')
    try:
        entry = float(data['entry_price'])
        target = float(data['target_price'])
        stop_loss = float(data['stop_loss'])
        tsl_pct = float(data.get('trailing_stop_pct') or 5)
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError('Prices and trailing stop % must be numbers.')
    if not all(math.isfinite(n) for n in (entry, target, stop_loss, tsl_pct)):
        raise ValueError('Prices and trailing stop % must be numbers.')
    try:
        expiry = datetime.strptime(str(data.get('expiry_date') or ''), '%Y-%m-%d')
    except ValueError:
        raise ValueError('Expiry date must be a valid date (YYYY-MM-DD).')
    try:
        risk = RiskCategory(data.get('risk_category') or 'medium')
    except ValueError:
        raise ValueError('Invalid risk category.')

    if min(entry, target, stop_loss) <= 0:
        raise ValueError('Prices must be greater than zero.')
    if max(entry, target, stop_loss) > MAX_PRICE:
        raise ValueError('Prices are too large.')
    if not stop_loss < entry < target:
        raise ValueError('Stop-loss must be below the entry price, and the target above it.')
    if not 0 < tsl_pct < 100:
        raise ValueError('Trailing stop % must be between 0 and 100.')

    return dict(symbol=symbol, exchange=exchange, entry_price=entry, target_price=target,
                stop_loss=stop_loss, trailing_stop_pct=tsl_pct, risk_category=risk,
                reasoning=str(data.get('reasoning') or ''), expiry_date=expiry)
