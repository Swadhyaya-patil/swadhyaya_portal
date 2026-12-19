"""Formatting helpers available in every template."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

IST = timezone(timedelta(hours=5, minutes=30))


def inr(value, decimals=2, signed=False):
    """Format rupees with Indian digit grouping: 1234567.5 -> ₹12,34,567.50"""
    if value is None:
        return '—'
    amount = Decimal(str(value)).quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)
    whole, _, fraction = f'{abs(amount):f}'.partition('.')
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    sign = '−' if amount < 0 else '+' if signed and amount > 0 else ''
    return f"{sign}₹{','.join(groups + [tail])}{'.' + fraction if fraction else ''}"


def ist(value, fmt='%d %b %Y'):
    """Format a stored UTC datetime in Indian time."""
    if value is None:
        return '—'
    return value.replace(tzinfo=timezone.utc).astimezone(IST).strftime(fmt)


def register(app):
    app.add_template_filter(inr)
    app.add_template_filter(ist)

    @app.context_processor
    def inject_now():
        return {'now': datetime.now(IST)}
